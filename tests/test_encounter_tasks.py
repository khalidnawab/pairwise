"""Encounter-anchored tasks: encounter_date, hidden sections, and workspace roots."""
import pytest

from pairwise.build import run_mismatch
from pairwise.config import REPO_ROOT, SIM_DB_REL, Paths, default_paths
from pairwise.masking import SECTION_NOT_FOUND, hide_sections
from pairwise.runner import execute_tool, first_message
from pairwise.tasks import Task, TaskError, load_tasks


def write(tmp_path, text):
    d = tmp_path / "tasks"
    d.mkdir(exist_ok=True)
    (d / "a.yaml").write_text(text, encoding="utf-8")
    return d


def test_encounter_date_and_hide_are_parsed(tmp_path):
    d = write(tmp_path, """
- id: p08-imaging
  patient_id: 2061
  encounter_date: 2025-01-15
  hide:
    - {encounter_id: 8693, section: imaging}
  prompt: Which study?
""")
    [t] = load_tasks(d)
    assert t.encounter_date == "2025-01-15"
    assert t.hide == ((8693, "imaging"),)
    assert t.to_dict()["hide"] == [[8693, "imaging"]]


@pytest.mark.parametrize("extra", [
    "encounter_date: 15/01/2025",
    "hide: {encounter_id: 1, section: imaging}",
    "hide: [{encounter_id: 0, section: imaging}]",
    "hide: [{encounter_id: 1, section: Imaging Study}]",
    "hide: [{encounter_id: 1}]",
    "hide: [{encounter_id: 1, section: imaging, extra: 1}]",
])
def test_bad_encounter_fields_are_rejected(tmp_path, extra):
    d = write(tmp_path, f"- id: t\n  patient_id: 1\n  prompt: q\n  {extra}\n")
    with pytest.raises(TaskError):
        load_tasks(d)


def test_first_message_names_todays_encounter():
    assert first_message(Task(id="t", patient_id=7, prompt="q")) == "Patient ID: 7\n\nq"
    assert first_message(Task(id="t", patient_id=7, prompt="q", encounter_date="2025-01-15")) == \
        "Patient ID: 7\nToday's encounter: 2025-01-15\n\nq"


HIDDEN = {(8693, "imaging")}


def test_hide_drops_the_section_from_encounter_detail_and_search():
    detail = {"encounter_id": 8693, "sections": [
        {"section_id": 1, "encounter_id": 8693, "section_type": "hpi", "section_text": "a"},
        {"section_id": 2, "encounter_id": 8693, "section_type": "imaging", "section_text": "US shows"}]}
    out = hide_sections("view_encounter_detail", {"encounter_id": 8693}, detail, HIDDEN)
    assert [s["section_type"] for s in out["sections"]] == ["hpi"]
    search = [{"section_id": 2, "encounter_id": 8693, "section_type": "imaging", "section_text": "US"},
              {"section_id": 3, "encounter_id": 8692, "section_type": "imaging", "section_text": "older US"}]
    assert [s["encounter_id"] for s in hide_sections("search_chart", {"query": "us"}, search, HIDDEN)] == [8692]


def test_hide_uses_result_type_for_view_results():
    items = [{"encounter_id": 8692, "section_text": "old"}, {"encounter_id": 8693, "section_text": "today"}]
    assert hide_sections("view_results", {"result_type": "imaging"}, items, HIDDEN) == [items[0]]
    assert hide_sections("view_results", {"result_type": "labs"}, items, HIDDEN) == items


def test_hide_answers_not_found_for_a_hidden_section_by_id():
    sec = {"section_id": 2, "encounter_id": 8693, "section_type": "imaging", "section_text": "US"}
    assert hide_sections("view_section", {"section_id": 2}, sec, HIDDEN) == SECTION_NOT_FOUND


def test_execute_tool_applies_hide_even_without_masking():
    class EHR:
        def call(self, name, args):
            return [{"encounter_id": 8693, "section_type": "imaging", "section_text": "x"}]

    out, is_error = execute_tool(EHR(), "search_chart", {}, [], False, HIDDEN)
    assert out == [] and not is_error


def test_run_mismatch_notices_encounter_fields():
    task = Task(id="t", patient_id=1, prompt="q", encounter_date="2025-01-15", hide=((5, "imaging"),))
    rec = {"task": task.to_dict()}
    assert run_mismatch(task, rec) is None
    assert "encounter date" in run_mismatch(Task(id="t", patient_id=1, prompt="q", hide=((5, "imaging"),)), rec)
    assert "hidden sections" in run_mismatch(
        Task(id="t", patient_id=1, prompt="q", encounter_date="2025-01-15"), rec)
    # runs recorded before these fields existed still match a task that doesn't use them
    assert run_mismatch(Task(id="t", patient_id=1, prompt="q"), {"task": {"prompt": "q", "patient_id": 1}}) is None


def test_paths_built_directly_never_point_outside_their_root(tmp_path, monkeypatch):
    monkeypatch.setenv("PAIRWISE_SIM_DB", str(tmp_path / "x.db"))
    assert Paths(tmp_path).sim_db == tmp_path / SIM_DB_REL


def test_only_a_workspace_inside_the_repo_reads_the_repo_dataset(tmp_path, monkeypatch):
    import pairwise.config as config
    repo = tmp_path / "repo"
    (repo / SIM_DB_REL).parent.mkdir(parents=True)
    (repo / SIM_DB_REL).write_bytes(b"")
    monkeypatch.setattr(config, "REPO_ROOT", repo)
    monkeypatch.delenv("PAIRWISE_SIM_DB", raising=False)
    ws = repo / "workspaces" / "eval"
    monkeypatch.setenv("PAIRWISE_ROOT", str(ws))
    assert default_paths().sim_db == repo / SIM_DB_REL
    outside = tmp_path / "elsewhere"
    monkeypatch.setenv("PAIRWISE_ROOT", str(outside))
    assert default_paths().sim_db == outside / SIM_DB_REL
    monkeypatch.setenv("PAIRWISE_SIM_DB", str(tmp_path / "x.db"))
    assert default_paths().sim_db == tmp_path / "x.db"


def _dx_db(path):
    import sqlite3
    con = sqlite3.connect(path)
    con.executescript("""
    CREATE TABLE longitudinal_encounters (encounter_id INTEGER, patient_id INTEGER, encounter_order INTEGER,
                                          source_question_ids TEXT);
    CREATE TABLE question_diagnoses (question_id INTEGER, diagnosis_id INTEGER, role TEXT);
    INSERT INTO longitudinal_encounters VALUES (10, 1, 1, '[100]'), (11, 1, 2, '[101]'), (20, 2, 1, '[102]');
    INSERT INTO question_diagnoses VALUES (100, 1, 'correct'), (101, 1, 'secondary'), (101, 2, 'correct'),
                                          (101, 3, 'distractor'), (102, 4, 'correct');
    """)
    con.commit()
    con.close()


def test_new_diagnoses_are_those_first_coded_at_the_encounter(tmp_path):
    from pairwise.masking import load_new_diagnoses
    db = tmp_path / "d.db"
    _dx_db(db)
    assert load_new_diagnoses(db, 1, {11}) == {2}      # 1 was coded earlier, 3 is only a distractor
    assert load_new_diagnoses(db, 1, {10}) == {1}
    assert load_new_diagnoses(db, 1, set()) == set()
    assert load_new_diagnoses(db, 1, {20}) == set()    # another patient's encounter


def test_hidden_diagnoses_leave_the_problem_list_only():
    from pairwise.masking import hide_diagnoses
    probs = [{"diagnosis_id": 1, "display_name": "a"}, {"diagnosis_id": 2, "display_name": "b"}]
    assert hide_diagnoses("view_problem_list", probs, {2}) == [probs[0]]
    chart = {"patient_id": 1, "active_problems": probs}
    assert hide_diagnoses("open_chart", chart, {2})["active_problems"] == [probs[0]]
    assert hide_diagnoses("search_chart", probs, {2}) == probs
    assert hide_diagnoses("view_problem_list", probs, set()) is probs


def test_execute_tool_hides_diagnoses_with_masking_off():
    class EHR:
        def call(self, name, args):
            return [{"diagnosis_id": 1}, {"diagnosis_id": 2}]

    out, _ = execute_tool(EHR(), "view_problem_list", {}, [], False, set(), {2})
    assert out == [{"diagnosis_id": 1}]


def test_rules_are_appended_to_the_system_prompt():
    from pairwise.runner import SYSTEM_PROMPT, system_prompt, variant_file
    assert system_prompt() == SYSTEM_PROMPT and system_prompt("  ") == SYSTEM_PROMPT
    assert system_prompt(" be exact \n") == SYSTEM_PROMPT + "\n\nbe exact"
    assert variant_file(None) == "model.json" and variant_file("rules") == "variant-rules.json"
