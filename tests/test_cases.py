import json
import re

from pairwise.cases import model_view, render_case
from pairwise.tasks import Task


def test_model_view_applies_hidden_sections_and_diagnoses():
    task = Task(id="t", patient_id=1, prompt="q", mask=False, hide=((5, "imaging"), (5, "diagnoses")))
    chart = {"encounters": [{"encounter_id": 5, "sections": [{"section_type": "hpi"}, {"section_type": "imaging"}]}],
             "results": {"imaging": [{"encounter_id": 5}, {"encounter_id": 4}], "labs": [{"encounter_id": 5}]},
             "medications": [], "problems": [{"diagnosis_id": 1}, {"diagnosis_id": 2}]}
    out = model_view(chart, task, {2})
    assert [s["section_type"] for s in out["encounters"][0]["sections"]] == ["hpi"]
    assert out["results"]["imaging"] == [{"encounter_id": 4}] and out["results"]["labs"] == [{"encounter_id": 5}]
    assert out["problems"] == [{"diagnosis_id": 1}]


def test_render_case_embeds_data_safely():
    task = Task(id="t", patient_id=1, prompt="</script><b>x")
    run = {"final_text": "answer", "settings": {"model": "m", "effort": "high"},
           "turns": [{"tool_calls": [{"name": "open_chart", "input": {}, "result": {"a": 1}, "is_error": False}]}]}
    page = render_case(task, run, {"encounters": []}, [])
    assert page.count("</script>") == 2 and "/*__" not in page
    data = json.loads(re.search(r'id="case-data">(.*?)</script>', page, re.S).group(1))
    assert data["task"]["prompt"] == "</script><b>x" and data["run"]["tool_calls"][0]["name"] == "open_chart"


def test_render_case_includes_variants():
    task = Task(id="t", patient_id=1, prompt="q")
    base = {"final_text": "base", "settings": {}, "turns": []}
    var = {"final_text": "with rules", "settings": {}, "turns": [], "variant": "rules", "rules": "be exact"}
    page = render_case(task, base, {"encounters": []}, [], [var])
    data = json.loads(re.search(r'id="case-data">(.*?)</script>', page, re.S).group(1))
    assert data["run"]["final_text"] == "base"
    assert data["variants"] == [{"name": "rules", "rules": "be exact", "run": {**data["run"], "final_text": "with rules", "variant": "rules", "rules": "be exact"}}]


def test_render_case_single_variant_carries_rules():
    task = Task(id="t", patient_id=1, prompt="q")
    var = {"final_text": "with rules", "settings": {}, "turns": [], "variant": "rules", "rules": "be exact"}
    page = render_case(task, var, {"encounters": []}, [])
    data = json.loads(re.search(r'id="case-data">(.*?)</script>', page, re.S).group(1))
    assert data["run"]["rules"] == "be exact" and data["variants"] == []
