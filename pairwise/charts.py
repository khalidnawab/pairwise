"""Fetch a patient's chart through the same masked tools the model used."""
from __future__ import annotations

from pathlib import Path

from .ehr import EHRToolError
from .io import read_json, write_json
from .masking import load_chart_problems, mask

RESULT_TYPES = ("labs", "imaging", "pathology")
DEMOGRAPHIC_FIELDS = ("name", "age", "sex", "race_ethnicity", "insurance", "pcp")


def chart_key(patient_id: int, mask_enabled: bool) -> str:
    return str(patient_id) if mask_enabled else f"{patient_id}-unmasked"


def _newest_first(items: list[dict]) -> list[dict]:
    return sorted(items, key=lambda x: (str(x.get("date") or ""), x.get("encounter_id") or 0), reverse=True)


def fetch_chart(ehr, patient_id: int, chart_problems: list[dict], *, mask_enabled: bool = True) -> dict:
    def get(tool: str, **args):
        raw = ehr.call(tool, args)
        return mask(tool, raw, chart_problems) if mask_enabled else raw

    summary = get("open_chart", patient_id=patient_id) or {}
    encounters = []
    for e in get("view_encounters", patient_id=patient_id) or []:
        d = get("view_encounter_detail", encounter_id=e["encounter_id"])
        if not isinstance(d, dict) or not isinstance(d.get("sections"), list):
            detail = d.get("error") if isinstance(d, dict) and "error" in d else repr(d)[:200]
            raise EHRToolError(f"encounter {e['encounter_id']} of patient {patient_id} could not be fetched: {detail}")
        sections = sorted(d["sections"], key=lambda s: s.get("section_order") or 0)
        encounters.append({
            "encounter_id": d.get("encounter_id"), "date": d.get("date"), "type": d.get("type"),
            "department": d.get("department"), "attending": d.get("attending"),
            "chief_complaint": d.get("chief_complaint"),
            "sections": [{"section_type": s.get("section_type"), "section_text": s.get("section_text") or ""}
                         for s in sections],
        })
    encounters = _newest_first(encounters)
    dates = {e["encounter_id"]: e["date"] for e in encounters}
    medications = _newest_first([
        {"encounter_id": s.get("encounter_id"), "date": dates.get(s.get("encounter_id")), "text": s.get("section_text") or ""}
        for s in get("view_medications", patient_id=patient_id) or []
    ])
    results = {
        rt: _newest_first([
            {"encounter_id": r.get("encounter_id"), "date": r.get("encounter_date"), "text": r.get("section_text") or ""}
            for r in get("view_results", patient_id=patient_id, result_type=rt) or []
        ])
        for rt in RESULT_TYPES
    }
    return {
        "patient_id": patient_id,
        "masked": mask_enabled,
        "demographics": {k: summary.get(k) for k in DEMOGRAPHIC_FIELDS},
        "allergies": summary.get("allergies") or [],
        "problems": get("view_problem_list", patient_id=patient_id) or [],
        "encounters": encounters,
        "medications": medications,
        "results": results,
    }


def load_or_fetch_chart(charts_dir: Path, ehr, db_path: Path, patient_id: int, mask_enabled: bool,
                        refresh: bool = False) -> tuple[str, dict]:
    key = chart_key(patient_id, mask_enabled)
    path = Path(charts_dir) / f"{key}.json"
    if path.exists() and not refresh:
        return key, read_json(path)
    chart = fetch_chart(ehr, patient_id, load_chart_problems(db_path, patient_id), mask_enabled=mask_enabled)
    write_json(path, chart)
    return key, chart
