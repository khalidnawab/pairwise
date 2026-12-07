"""Standalone, read-only HTML pages: one per run task, with the chart as the model could see it."""
from __future__ import annotations

import html
import json
import re
from pathlib import Path

from .build import run_mismatch
from .charts import fetch_chart
from .config import Paths
from .io import read_json
from .masking import DIAGNOSES, _norm_type, load_chart_problems, load_new_diagnoses
from .runner import variant_file
from .tasks import Task

PAGE_DIR = Path(__file__).resolve().parent / "page"


def model_view(chart: dict, task: Task, hidden_dx: set[int]) -> dict:
    """Apply the task's `hide` entries to a fetched chart, the same way the runner does for tool replies."""
    hidden = {(eid, _norm_type(sec)) for eid, sec in task.hide if sec != DIAGNOSES}

    def gone(eid, stype) -> bool:
        try:
            return (int(eid), _norm_type(stype)) in hidden
        except (TypeError, ValueError):
            return False

    encounters = [{**e, "sections": [s for s in e.get("sections", []) if not gone(e.get("encounter_id"), s.get("section_type"))]}
                  for e in chart.get("encounters", [])]
    results = {rt: [r for r in items if not gone(r.get("encounter_id"), rt)] for rt, items in chart.get("results", {}).items()}
    medications = [m for m in chart.get("medications", []) if not gone(m.get("encounter_id"), "medications")]
    problems = [p for p in chart.get("problems", []) if p.get("diagnosis_id") not in hidden_dx]
    return {**chart, "encounters": encounters, "results": results, "medications": medications, "problems": problems}


def hidden_notes(task: Task, chart: dict, hidden_dx: set[int]) -> list[str]:
    dates = {e.get("encounter_id"): e.get("date") for e in chart.get("encounters", [])}
    out = []
    for eid, sec in task.hide:
        when = dates.get(eid) or f"encounter {eid}"
        if sec == DIAGNOSES:
            n = len([p for p in chart.get("problems", []) if p.get("diagnosis_id") in hidden_dx])
            out.append(f"{n} diagnos{'is' if n == 1 else 'es'} first coded at the {when} visit, left off the problem list")
        else:
            out.append(f"the {sec.replace('_', ' ')} section of the {when} visit")
    return out


def _script_json(obj) -> str:
    # Safe inside <script type="application/json">: no "</script>" or "<!--" can appear.
    return json.dumps(obj, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def _run_data(run: dict) -> dict:
    keep = ("variant", "rules", "served_by", "settings", "usage", "final_text", "fallback_used", "truncated", "budget_exhausted", "finished_at")
    return {**{k: run.get(k) for k in keep},
            "tool_calls": [{k: c.get(k) for k in ("name", "input", "result", "is_error")}
                           for t in run.get("turns", []) for c in t.get("tool_calls", [])]}


def render_case(task: Task, run: dict, chart: dict, hidden: list[str], variants: list[dict] | None = None) -> str:
    studio = (PAGE_DIR / "studio.html").read_text(encoding="utf-8")
    css = re.search(r"<style>(.*?)</style>", studio, re.S).group(1)
    page = (PAGE_DIR / "case.html").read_text(encoding="utf-8")
    data = {
        "task": task.to_dict(),
        "chart": chart,
        "hidden": hidden,
        "run": _run_data(run),
        "variants": [{"name": v.get("variant") or "variant", "rules": v.get("rules") or "", "run": _run_data(v)}
                     for v in variants or []],
    }
    return (page.replace("/*__STUDIO_CSS__*/", css)
                .replace("/*__TITLE__*/", html.escape(f"{task.id} · patient {task.patient_id}"))
                .replace("/*__CASE_DATA__*/", _script_json(data)))


def write_cases(paths: Paths, tasks: list[Task], ehr, out_dir: Path,
                with_variants: bool = False, variant: str | None = None) -> tuple[list[Path], list[tuple[str, str]]]:
    """variant puts that variant's answer on the page instead of the baseline.
    with_variants also puts each up-to-date variants/variant-*.json answer on the page, after the baseline."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written, skipped = [], []
    for task in tasks:
        model_json = paths.runs_dir / task.id / variant_file(variant)
        if not model_json.exists():
            skipped.append((task.id, f"no {variant + ' variant' if variant else 'model'} run"))
            continue
        run = read_json(model_json)
        mismatch = run_mismatch(task, run)
        if mismatch:
            skipped.append((task.id, mismatch))
            continue
        chart = fetch_chart(ehr, task.patient_id, load_chart_problems(paths.sim_db, task.patient_id), mask_enabled=task.mask)
        hidden_dx = load_new_diagnoses(paths.sim_db, task.patient_id, {e for e, s in task.hide if s == DIAGNOSES})
        notes = hidden_notes(task, chart, hidden_dx)
        variants = []
        if with_variants:
            for f in sorted((paths.runs_dir / task.id).glob("variant-*.json")):
                v = read_json(f)
                if run_mismatch(task, v):
                    skipped.append((f"{task.id} ({f.stem})", "variant run is out of date; left off the page"))
                else:
                    variants.append(v)
        out = out_dir / f"{task.id}.html"
        out.write_text(render_case(task, run, model_view(chart, task, hidden_dx), notes, variants), encoding="utf-8")
        written.append(out)
    return written, skipped
