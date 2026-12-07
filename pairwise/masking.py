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


def hide_sections(tool: str, args: dict, obs: Any, hidden: set[tuple[int, str]]) -> Any:
    """Remove the task's hidden (encounter_id, section_type) pairs from a tool reply.

    Sections carry encounter_id and section_type (encounter detail, view_section, search_chart).
    view_results items carry only encounter_id; their type is the call's result_type.
    """
    if not hidden:
        return obs
    result_type = _norm_type(args.get("result_type", "")) if tool == "view_results" else None

    def is_hidden(o: Any) -> bool:
        if not isinstance(o, dict) or "encounter_id" not in o:
            return False
        stype = o.get("section_type")
        stype = _norm_type(stype) if stype is not None else result_type
        try:
            eid = int(o["encounter_id"])
        except (TypeError, ValueError):
            return False
        return stype is not None and (eid, stype) in hidden

    def walk(o: Any) -> Any:
        if isinstance(o, list):
            return [walk(i) for i in o if not is_hidden(i)]
        if isinstance(o, dict):
            return {k: walk(v) for k, v in o.items()}
        return o

    if is_hidden(obs):  # a single section asked for by id
        return dict(SECTION_NOT_FOUND)
    return walk(obs)


# A `hide` entry with this section name hides the diagnoses first coded at that encounter.
DIAGNOSES = "diagnoses"


def load_new_diagnoses(db_path: Path, patient_id: int, encounter_ids) -> set[int]:
    """Diagnosis ids first coded at one of encounter_ids (not at any earlier encounter of the patient).

    An encounter's coded diagnoses are the non-distractor diagnoses of the board questions it was built from.
    """
    encounter_ids = {int(e) for e in encounter_ids}
    if not encounter_ids:
        return set()
    con = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        rows = con.execute(
            "SELECT encounter_id, source_question_ids FROM longitudinal_encounters "
            "WHERE CAST(patient_id AS TEXT) = ? ORDER BY encounter_order, encounter_id", (str(patient_id),)).fetchall()
        first: dict[int, int] = {}
        for eid, qids in rows:
            for q in json.loads(qids or "[]"):
                for (d,) in con.execute("SELECT diagnosis_id FROM question_diagnoses "
                                        "WHERE question_id = ? AND role != 'distractor'", (q,)):
                    first.setdefault(int(d), int(eid))
    finally:
        con.close()
    return {d for d, eid in first.items() if eid in encounter_ids}


def hide_diagnoses(tool: str, obs: Any, dx_ids: set[int]) -> Any:
    """Drop the given diagnosis ids from the problem list (view_problem_list, open_chart)."""
    if not dx_ids:
        return obs

    def keep(p: Any) -> bool:
        return not (isinstance(p, dict) and p.get("diagnosis_id") in dx_ids)

    if tool == "view_problem_list" and isinstance(obs, list):
        return [p for p in obs if keep(p)]
    if tool == "open_chart" and isinstance(obs, dict) and isinstance(obs.get("active_problems"), list):
        return {**obs, "active_problems": [p for p in obs["active_problems"] if keep(p)]}
    return obs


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
