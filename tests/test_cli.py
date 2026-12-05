import json

from pairwise.cli import main, task_state
from pairwise.config import Paths
from pairwise.io import write_json


def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("PAIRWISE_ROOT", str(tmp_path))
    (tmp_path / "tasks").mkdir()
    (tmp_path / "tasks" / "a.yaml").write_text(
        "- {id: one, patient_id: 1679, prompt: Q}\n- {id: two, patient_id: 1679, prompt: Q}\n"
        "- {id: three, patient_id: 1679, prompt: Q}\n- {id: four, patient_id: 1679, prompt: Q}\n", encoding="utf-8")
    p = Paths(tmp_path)
    write_json(p.runs_dir / "two" / "error.json", {"error": "x"})
    write_json(p.runs_dir / "three" / "model.json", {"final_text": "A", "truncated": True, "fallback_used": False})
    write_json(p.runs_dir / "four" / "model.json", {"final_text": "A", "truncated": False, "fallback_used": False})
    (p.runs_dir / "four" / "ideal.md").write_text("B", encoding="utf-8")
    return p


def test_task_state(tmp_path, monkeypatch):
    p = setup(tmp_path, monkeypatch)
    assert task_state(p, "one") == ("no run", [])
    assert task_state(p, "two") == ("run failed (see error.json)", [])
    assert task_state(p, "three") == ("needs ideal.md", ["answer truncated"])
    assert task_state(p, "four") == ("ready", [])


def test_status_command(tmp_path, monkeypatch, capsys):
    setup(tmp_path, monkeypatch)
    assert main(["status"]) == 0
    out = capsys.readouterr().out
    assert "four" in out and "ready" in out and "1 of 4 ready" in out


def test_bad_task_file_is_reported(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PAIRWISE_ROOT", str(tmp_path))
    (tmp_path / "tasks").mkdir()
    (tmp_path / "tasks" / "x.yaml").write_text("- {id: BAD, patient_id: 1, prompt: q}\n", encoding="utf-8")
    assert main(["status"]) == 2
    assert "x.yaml" in capsys.readouterr().err


def test_run_unknown_task_id(tmp_path, monkeypatch, capsys):
    setup(tmp_path, monkeypatch)
    assert main(["run", "--task", "nope"]) == 2
    assert "unknown task id" in capsys.readouterr().err


def test_export_command(tmp_path, monkeypatch, capsys):
    p = setup(tmp_path, monkeypatch)
    write_json(p.key_path, {"tasks": {"four": {"latest": "v", "versions": {"v": {"model_slot": 1, "model": "m"}}}}})
    write_json(p.ratings_path, {"documents": [{"id": "u1", "data": {"tasks": {"four": {
        "version": "v", "preference": 8, "scores": {}, "danger": {}, "comments": {}}}}}]})
    assert main(["export"]) == 0
    assert (tmp_path / "results.csv").exists()
    row = json.loads((tmp_path / "results.jsonl").read_text(encoding="utf-8"))
    assert row["signed_pref"] == 4


def test_build_reports_chart_fetch_error(tmp_path, monkeypatch, capsys):
    from pairwise.ehr import EHRToolError

    setup(tmp_path, monkeypatch)

    def boom(*a, **k):
        raise EHRToolError("encounter 5 of patient 1679 could not be fetched: Encounter not found")
    monkeypatch.setattr("pairwise.build.build_site", boom)
    assert main(["build"]) == 3
    assert "encounter 5" in capsys.readouterr().err
