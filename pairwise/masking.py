"""Keep the answer out of what the model (and the raters) see.

Same rules as the simulator's /env endpoints (epic_sim/app/services/env_service.py):
assessment and plan sections are removed, and the problem list is replaced by the
patient's documented chronic conditions instead of the graph-derived diagnoses,
which are the benchmark's reference answers.
"""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

OUTCOME_SECTIONS = frozenset({"assessment", "plan"})
# What the simulator itself answers for a section the caller may not see; runner.execute_tool
# treats a dict whose only key is "error" as a failed tool call.
SECTION_NOT_FOUND = {"error": "Section not found or access denied"}


def _norm_type(value: Any) -> str:
    return re.sub(r"[\s-]+", "_", str(value).strip().lower())


def is_outcome_type(value: Any) -> bool:
    """True for assessment/plan section types, including variants like "Assessment and Plan"."""
    t = _norm_type(value)
    return t in OUTCOME_SECTIONS or "assessment" in t or t.endswith("_plan") or t.startswith("plan_")


def _is_outcome_section(obj: Any) -> bool:
    return isinstance(obj, dict) and "section_type" in obj and is_outcome_type(obj["section_type"])


def strip_outcome_sections(obj: Any) -> Any:
    """Recursively remove assessment/plan sections (returns new objects).

    Outcome sections inside lists are dropped; an outcome section that is itself the object
    (e.g. a view_section reply) or a dict value becomes the simulator's not-found error.
    """
    if isinstance(obj, list):
        return [strip_outcome_sections(i) for i in obj if not _is_outcome_section(i)]
    if isinstance(obj, dict):
        if _is_outcome_section(obj):
            return dict(SECTION_NOT_FOUND)
        return {k: strip_outcome_sections(v) for k, v in obj.items()
                if not (isinstance(v, str) and is_outcome_type(k))}
    return obj


def replace_problem_list(tool: str, obs: Any, chart_problems: list[dict]) -> Any:
    if tool == "view_problem_list":
        return [dict(p) for p in chart_problems]
    if tool == "open_chart" and isinstance(obs, dict) and "active_problems" in obs:
        return {**obs, "active_problems": [dict(p) for p in chart_problems]}
    return obs


def mask(tool: str, obs: Any, chart_problems: list[dict]) -> Any:
    return replace_problem_list(tool, strip_outcome_sections(obs), chart_problems)


def chart_problems_from_profile(profile: dict) -> list[dict]:
    out = []
    for c in profile.get("chronic_conditions") or []:
        name = c if not isinstance(c, dict) else (c.get("name") or c.get("condition") or "")
        if name:
            out.append({"display_name": str(name), "source": "chart_history"})
    return out


def load_chart_problems(db_path: Path, patient_id: int) -> list[dict]:
    db_path = Path(db_path)
    if not db_path.exists():
        raise FileNotFoundError(f"benchmark database not found: {db_path}")
    con = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        row = con.execute(
            "SELECT profile FROM longitudinal_patients WHERE CAST(patient_id AS TEXT) = ?",
            (str(patient_id),),
        ).fetchone()
    finally:
        con.close()
    if row is None:
        raise KeyError(f"patient {patient_id} is not in {db_path.name}")
    profile = json.loads(row[0]) if isinstance(row[0], str) else (row[0] or {})
    return chart_problems_from_profile(profile)
