import json

from pairwise.charts import chart_key, fetch_chart, load_or_fetch_chart
from tests.conftest import CHRONIC_1679

PROBLEMS = [{"display_name": n, "source": "chart_history"} for n in CHRONIC_1679]


def test_fetch_chart_is_masked_and_sorted(fake_ehr, sim_fx):
    c = fetch_chart(fake_ehr, 1679, PROBLEMS)
    assert c["masked"] is True and c["patient_id"] == 1679
    assert c["problems"] == PROBLEMS
    assert c["demographics"]["age"] == sim_fx["open_chart"]["age"]
    assert c["allergies"] == sim_fx["open_chart"]["allergies"]
    dates = [e["date"] for e in c["encounters"]]
    assert dates == sorted(dates, reverse=True) and len(dates) == len(sim_fx["view_encounters"])
    types = {s["section_type"] for e in c["encounters"] for s in e["sections"]}
    assert "assessment" not in types and "plan" not in types and "hpi" in types
    assert set(c["results"]) == {"labs", "imaging", "pathology"}
    assert all({"date", "text", "encounter_id"} <= set(m) for m in c["medications"])
    assert "icd10_code" not in json.dumps(c)


def test_unmasked_chart_keeps_coded_problems(fake_ehr):
    c = fetch_chart(fake_ehr, 1679, PROBLEMS, mask_enabled=False)
    assert c["masked"] is False
    assert any("icd10_code" in p for p in c["problems"])


def test_chart_key():
    assert chart_key(1679, True) == "1679"
    assert chart_key(1679, False) == "1679-unmasked"


def test_cache_is_reused_unless_refreshed(tmp_path, fake_ehr, monkeypatch):
    monkeypatch.setattr("pairwise.charts.load_chart_problems", lambda db, pid: PROBLEMS)
    key, chart = load_or_fetch_chart(tmp_path, fake_ehr, tmp_path / "db", 1679, True)
    assert key == "1679" and (tmp_path / "1679.json").exists()
    n = len(fake_ehr.calls)
    load_or_fetch_chart(tmp_path, fake_ehr, tmp_path / "db", 1679, True)
    assert len(fake_ehr.calls) == n
    load_or_fetch_chart(tmp_path, fake_ehr, tmp_path / "db", 1679, True, refresh=True)
    assert len(fake_ehr.calls) > n


def test_fetch_chart_raises_when_an_encounter_detail_errors(fake_ehr, sim_fx):
    import pytest

    from pairwise.ehr import EHRToolError

    bad_id = sim_fx["view_encounters"][0]["encounter_id"]
    real = fake_ehr.call

    def call(name, args):
        if name == "view_encounter_detail" and args.get("encounter_id") == bad_id:
            return {"error": "Encounter not found"}
        return real(name, args)

    fake_ehr.call = call
    with pytest.raises(EHRToolError, match=str(bad_id)):
        fetch_chart(fake_ehr, 1679, PROBLEMS)
