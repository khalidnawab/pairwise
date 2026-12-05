import json
import sqlite3

import pytest

from pairwise.masking import (chart_problems_from_profile, load_chart_problems, mask,
                              strip_outcome_sections)
from tests.conftest import CHRONIC_1679

PROBLEMS = [{"display_name": n, "source": "chart_history"} for n in CHRONIC_1679]


def test_strip_drops_assessment_and_plan_sections_at_any_depth():
    obs = {"sections": [{"section_type": "hpi", "section_text": "a"},
                        {"section_type": "Assessment", "section_text": "dx"},
                        {"section_type": "plan", "section_text": "rx"}],
           "nested": [[{"section_type": "plan", "section_text": "x"}]]}
    out = strip_outcome_sections(obs)
    assert [s["section_type"] for s in out["sections"]] == ["hpi"]
    assert out["nested"] == [[]]


def test_strip_drops_string_assessment_keys_but_keeps_other_types():
    out = strip_outcome_sections({"assessment": "dx", "plan": {"keep": 1}, "hpi": "a"})
    assert out == {"plan": {"keep": 1}, "hpi": "a"}


def test_mask_replaces_problem_list_tools(sim_fx):
    assert mask("view_problem_list", sim_fx["view_problem_list"], PROBLEMS) == PROBLEMS
    chart = mask("open_chart", sim_fx["open_chart"], PROBLEMS)
    assert chart["active_problems"] == PROBLEMS
    assert chart["name"] == sim_fx["open_chart"]["name"]
    assert "icd10_code" not in json.dumps(chart)


def test_mask_strips_fixture_assessment(sim_fx):
    details = sim_fx["view_encounter_detail"]
    assert any(s["section_type"] == "assessment" for d in details.values() for s in d["sections"])
    for d in details.values():
        out = mask("view_encounter_detail", d, PROBLEMS)
        assert all(s["section_type"] not in ("assessment", "plan") for s in out["sections"])


def test_mask_leaves_other_tools_untouched(sim_fx):
    assert mask("view_medications", sim_fx["view_medications"], PROBLEMS) == sim_fx["view_medications"]


def test_mask_returns_copies_not_the_input(sim_fx):
    original = json.dumps(sim_fx["open_chart"], sort_keys=True)
    mask("open_chart", sim_fx["open_chart"], PROBLEMS)
    assert json.dumps(sim_fx["open_chart"], sort_keys=True) == original


def test_chart_problems_from_profile_handles_strings_dicts_and_blanks():
    profile = {"chronic_conditions": ["Asthma", {"name": "CKD"}, {"condition": "HTN"}, ""]}
    assert chart_problems_from_profile(profile) == [
        {"display_name": "Asthma", "source": "chart_history"},
        {"display_name": "CKD", "source": "chart_history"},
        {"display_name": "HTN", "source": "chart_history"},
    ]


def test_load_chart_problems_reads_sqlite(tmp_path):
    db = tmp_path / "bench.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE longitudinal_patients (patient_id INTEGER, profile TEXT)")
    con.execute("INSERT INTO longitudinal_patients VALUES (1679, ?)",
                (json.dumps({"chronic_conditions": CHRONIC_1679}),))
    con.commit()
    con.close()
    assert load_chart_problems(db, 1679) == PROBLEMS
    with pytest.raises(KeyError):
        load_chart_problems(db, 9999)


def test_load_chart_problems_missing_db(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_chart_problems(tmp_path / "missing.db", 1)


NOT_FOUND = {"error": "Section not found or access denied"}


@pytest.mark.parametrize("stype", ["assessment", "Assessment", " plan ", "Assessment and Plan",
                                   "assessment_plan", "assessment-plan", "clinical assessment",
                                   "treatment_plan", "plan_of_care", "Plan of Care", "PLAN"])
def test_top_level_outcome_section_becomes_not_found(stype):
    obs = {"section_id": 1138, "section_type": stype, "section_text": "Dx: cholecystitis"}
    assert mask("view_section", obs, PROBLEMS) == NOT_FOUND
    assert strip_outcome_sections(obs) == NOT_FOUND


@pytest.mark.parametrize("stype", ["Assessment and Plan", "assessment_plan", "treatment-plan", "Plan of care"])
def test_outcome_variants_dropped_from_lists(stype):
    out = strip_outcome_sections([{"section_type": "hpi"}, {"section_type": stype}])
    assert out == [{"section_type": "hpi"}]


def test_nested_outcome_dict_in_dict_is_replaced():
    obs = {"encounter": {"section": {"section_type": "assessment", "section_text": "dx"}, "id": 1}}
    out = strip_outcome_sections(obs)
    assert out == {"encounter": {"section": NOT_FOUND, "id": 1}}
    assert "dx" not in json.dumps(out)


@pytest.mark.parametrize("stype", ["planned_procedures", "hpi", "explanation", "physical_exam"])
def test_non_outcome_types_are_kept(stype):
    obs = {"section_type": stype, "section_text": "x"}
    assert mask("view_section", obs, PROBLEMS) == obs
