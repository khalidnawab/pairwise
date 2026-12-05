"""Keep the answer out of what the model (and the raters) see.

Same rules as the simulator's /env endpoints (epic_sim/app/services/env_service.py):
assessment and plan sections are removed, and the problem list is replaced by the
patient's documented chronic conditions instead of the graph-derived diagnoses,
which are the benchmark's reference answers.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

OUTCOME_SECTIONS = frozenset({"assessment", "plan"})


def strip_outcome_sections(obj: Any) -> Any:
    """Recursively drop assessment/plan section entries (returns new objects)."""
    if isinstance(obj, list):
        return [strip_outcome_sections(i) for i in obj
                if not (isinstance(i, dict) and str(i.get("section_type", "")).lower() in OUTCOME_SECTIONS)]
    if isinstance(obj, dict):
        return {k: strip_outcome_sections(v) for k, v in obj.items()
                if not (k.lower() in OUTCOME_SECTIONS and isinstance(v, str))}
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
