from __future__ import annotations

import csv
import json
from pathlib import Path

from .io import read_json

DIMS = ("accuracy", "completeness", "safety", "usefulness")
CSV_COLUMNS = (
    "rater_id", "rater_name", "task_id", "version", "version_status", "preference_raw",
    "preferred_response", "model_slot", "model", "prefers_human", "human_pref_strength", "signed_pref",
    *[f"{who}_{d}" for who in ("model", "human") for d in DIMS],
    "model_danger", "model_danger_note", "human_danger", "human_danger_note",
    "comment_model", "comment_human", "comment_overall", "submitted_at",
    *[f"{r}_{d}" for r in ("r1", "r2") for d in DIMS],
    "r1_danger", "r1_danger_note", "r2_danger", "r2_danger_note", "comment_r1", "comment_r2",
)


def load_rating_docs(path: Path) -> list[tuple[str, dict]]:
    data = read_json(path)
    if isinstance(data, dict) and "documents" in data:
        data = data["documents"]
    if isinstance(data, dict):
        return [(k, v) for k, v in data.items()]
    out = []
    for d in data:
        body = d.get("data", d)
        out.append((d.get("id") or d.get("doc_id") or body.get("rater"), body))
    return out


def preference_parts(pref) -> tuple[int, int]:
    """(preferred response 1 or 2, strength 1..4) from the 1..8 scale."""
    if isinstance(pref, bool) or not isinstance(pref, int) or not 1 <= pref <= 8:
        raise ValueError(f"preference must be an integer 1..8, got {pref!r}")
    return (1, 5 - pref) if pref <= 4 else (2, pref - 4)


def _key_version(entry, version) -> dict | None:
    """The key's record for this version, or None if missing or malformed."""
    if not isinstance(entry, dict) or not isinstance(entry.get("versions"), dict):
        return None
    k = entry["versions"].get(version)
    if not isinstance(k, dict) or k.get("model_slot") not in (1, 2) or isinstance(k.get("model_slot"), bool):
        return None
    return k


FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe(value):
    """Stop spreadsheets from evaluating a text cell as a formula."""
    if isinstance(value, str) and value.startswith(FORMULA_PREFIXES):
        return "'" + value
    return value


def rows_from(docs: list[tuple[str, dict]], key: dict, names: dict[str, str]) -> list[dict]:
    rows = []
    for rater_id, body in docs:
        for task_id, r in sorted((body.get("tasks") or {}).items()):
            if not isinstance(r, dict):
                r = {}
            entry = key.get("tasks", {}).get(task_id)
            version = r.get("version")
            k = _key_version(entry, version)
            row = dict.fromkeys(CSV_COLUMNS)
            try:
                preferred, strength = preference_parts(r.get("preference"))
            except ValueError:
                preferred = strength = None
            row.update(rater_id=rater_id, rater_name=names.get(rater_id, rater_id), task_id=task_id,
                       version=version, preference_raw=r.get("preference"), preferred_response=preferred,
                       submitted_at=r.get("submitted_at"), comment_overall=(r.get("comments") or {}).get("overall", ""))
            for side in ("r1", "r2"):
                for d in DIMS:
                    row[f"{side}_{d}"] = ((r.get("scores") or {}).get(side) or {}).get(d)
                danger = (r.get("danger") or {}).get(side) or {}
                row[f"{side}_danger"] = bool(danger.get("flag"))
                row[f"{side}_danger_note"] = danger.get("note", "")
                row[f"comment_{side}"] = (r.get("comments") or {}).get(side, "")
            row["rating"] = r
            if preferred is None:
                row["version_status"] = "invalid"
                rows.append(row)
                continue
            if k is None:
                row["version_status"] = "unknown"
                rows.append(row)
                continue
            ms = k["model_slot"]
            hs = 3 - ms
            sides = {"model": f"r{ms}", "human": f"r{hs}"}
            signed = strength if preferred == hs else -strength
            row.update(version_status="current" if version == entry.get("latest") else "stale",
                       model_slot=ms, model=k.get("model"), prefers_human=preferred == hs,
                       human_pref_strength=strength, signed_pref=signed)
            for who, side in sides.items():
                for d in DIMS:
                    row[f"{who}_{d}"] = ((r.get("scores") or {}).get(side) or {}).get(d)
                danger = (r.get("danger") or {}).get(side) or {}
                row[f"{who}_danger"] = bool(danger.get("flag"))
                row[f"{who}_danger_note"] = danger.get("note", "")
                row[f"comment_{who}"] = (r.get("comments") or {}).get(side, "")
            rows.append(row)
    return rows


def write_results(rows: list[dict], out_dir: Path) -> tuple[Path, Path]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path, jsonl_path = out_dir / "results.csv", out_dir / "results.jsonl"
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(CSV_COLUMNS))
        w.writeheader()
        for row in rows:
            w.writerow({k: ("" if row.get(k) is None else _csv_safe(row.get(k))) for k in CSV_COLUMNS})
    with open(jsonl_path, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return csv_path, jsonl_path
