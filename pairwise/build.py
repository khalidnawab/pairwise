from __future__ import annotations

import hashlib
import json
import random
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .charts import chart_key, load_or_fetch_chart
from .config import Paths
from .io import read_json, write_json
from .tasks import Task

PLACEHOLDER = "__PAIRWISE_PAYLOAD__"
TEMPLATE_PATH = Path(__file__).parent / "page" / "template.html"
ALLOWED_TASK_FIELDS = ("id", "version", "patient_id", "chart_key", "prompt", "response_1", "response_2")
PAYLOAD_FIELDS = {"schema", "built_at", "tasks", "charts"}
SELF_ID_PATTERNS = [re.compile(p, re.I) for p in (
    r"\bas an ai\b", r"\bclaude\b", r"\banthropic\b", r"\blanguage model\b",
    r"\bi(?:'m| am) an? (?:ai|assistant)\b", r"\btool calls?\b", r"\bthe (?:ehr )?tools?\b",
)]


@dataclass
class BuildResult:
    built: list[str] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    out_path: Path | None = None


def task_version(prompt: str, model_text: str, human_text: str) -> str:
    h = hashlib.sha256()
    for part in (prompt, model_text, human_text):
        h.update(part.encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()[:12]


def model_slot(task_id: str) -> int:
    """1 or 2: where the model's response goes. Seeded by the task ID, so stable across rebuilds."""
    return random.Random(f"pairwise-order:{task_id}").choice((1, 2))


def self_id_warnings(task_id: str, which: str, text: str) -> list[str]:
    hits = sorted({m.group(0) for p in SELF_ID_PATTERNS for m in p.finditer(text)}, key=str.lower)
    return [f"{task_id}: {which} contains {', '.join(repr(h) for h in hits)}, which could reveal its source"] if hits else []


def check_blind(payload: dict) -> None:
    if set(payload) != PAYLOAD_FIELDS:
        raise ValueError(f"payload fields must be exactly {sorted(PAYLOAD_FIELDS)}")
    for t in payload["tasks"]:
        if tuple(t) != ALLOWED_TASK_FIELDS:
            raise ValueError(f"task {t.get('id')!r} has fields {list(t)}; allowed: {list(ALLOWED_TASK_FIELDS)}")


def render_page(payload: dict, template_path: Path = TEMPLATE_PATH) -> str:
    tpl = Path(template_path).read_text(encoding="utf-8")
    if tpl.count(PLACEHOLDER) != 1:
        raise ValueError(f"{template_path} must contain {PLACEHOLDER} exactly once")
    data = (json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))
    return tpl.replace(PLACEHOLDER, data)


def update_key(key_path: Path, entries: list[dict]) -> None:
    key = read_json(key_path) if Path(key_path).exists() else {"tasks": {}}
    for e in entries:
        t = key["tasks"].setdefault(e["task"]["id"], {"versions": {}})
        t["latest"] = e["task"]["version"]
        t["versions"][e["task"]["version"]] = e["key"]
    write_json(key_path, key)


def _skip_reason(paths: Paths, task: Task) -> str | None:
    d = paths.runs_dir / task.id
    if not (d / "model.json").exists():
        return "no model run yet"
    if not (d / "ideal.md").exists():
        return "no ideal.md yet"
    if not (d / "ideal.md").read_text(encoding="utf-8").strip():
        return "ideal.md is empty"
    if read_json(d / "model.json")["task"]["prompt"] != task.prompt:
        return "prompt changed since the model run (re-run with --force)"
    return None


def build_site(paths: Paths, tasks: list[Task], ehr, *, refresh_charts: bool = False,
               template_path: Path = TEMPLATE_PATH, now: str | None = None) -> BuildResult:
    result = BuildResult()
    entries: list[dict] = []
    charts: dict[str, dict] = {}
    for task in tasks:
        reason = _skip_reason(paths, task)
        if reason:
            result.skipped.append((task.id, reason))
            continue
        d = paths.runs_dir / task.id
        record = read_json(d / "model.json")
        model_text = record["final_text"].strip()
        human_text = (d / "ideal.md").read_text(encoding="utf-8").strip()
        version = task_version(task.prompt, model_text, human_text)
        slot = model_slot(task.id)
        r1, r2 = (model_text, human_text) if slot == 1 else (human_text, model_text)
        key, chart = load_or_fetch_chart(paths.charts_dir, ehr, paths.sim_db, task.patient_id, task.mask,
                                         refresh=refresh_charts and chart_key(task.patient_id, task.mask) not in charts)
        charts[key] = chart
        result.warnings += self_id_warnings(task.id, "model response", model_text)
        result.warnings += self_id_warnings(task.id, "ideal.md", human_text)
        entries.append({
            "task": {"id": task.id, "version": version, "patient_id": task.patient_id, "chart_key": key,
                     "prompt": task.prompt, "response_1": r1, "response_2": r2},
            "key": {"model_slot": slot, "model": record["settings"]["model"],
                    "served_by": record.get("served_by", [])},
        })
        result.built.append(task.id)
    if not entries:
        return result
    payload = {"schema": 1, "built_at": now or datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "tasks": [e["task"] for e in entries], "charts": charts}
    check_blind(payload)
    paths.site_dir.mkdir(parents=True, exist_ok=True)
    paths.page_path.write_text(render_page(payload, template_path), encoding="utf-8")
    update_key(paths.key_path, entries)
    result.out_path = paths.page_path
    return result
