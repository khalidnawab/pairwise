import json

import pytest

from pairwise.cli import build_parser, main, task_state
from pairwise.config import Paths
from pairwise.io import write_json
from pairwise.tasks import Task

T = {i: Task(id=i, patient_id=1679, prompt="Q") for i in ("one", "two", "three", "four")}


def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("PAIRWISE_ROOT", str(tmp_path))
    (tmp_path / "tasks").mkdir()
    (tmp_path / "tasks" / "a.yaml").write_text(
        "- {id: one, patient_id: 1679, prompt: Q}\n- {id: two, patient_id: 1679, prompt: Q}\n"
        "- {id: three, patient_id: 1679, prompt: Q}\n- {id: four, patient_id: 1679, prompt: Q}\n", encoding="utf-8")
    p = Paths(tmp_path)
    write_json(p.runs_dir / "two" / "error.json", {"error": "x"})
    write_json(p.runs_dir / "three" / "model.json", {"task": T["three"].to_dict(), "final_text": "A", "truncated": True,
                                                    "fallback_used": False})
    write_json(p.runs_dir / "four" / "model.json", {"task": T["four"].to_dict(), "final_text": "A", "truncated": False,
                                                   "fallback_used": False, "settings": {"model": "m"}})
    (p.runs_dir / "four" / "ideal.md").write_text("B", encoding="utf-8")
    return p


def test_task_state(tmp_path, monkeypatch):
    p = setup(tmp_path, monkeypatch)
    assert task_state(p, T["one"]) == ("no run", [])
    assert task_state(p, T["two"]) == ("run failed (see error.json)", [])
    assert task_state(p, T["three"]) == ("needs ideal.md", ["answer truncated"])
    assert task_state(p, T["four"]) == ("ready", [])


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


def test_task_state_reports_run_mismatches(tmp_path, monkeypatch):
    p = setup(tmp_path, monkeypatch)
    assert task_state(p, Task(id="four", patient_id=1680, prompt="Q"))[0] == \
        "patient changed since the model run (re-run with --force)"
    assert task_state(p, Task(id="four", patient_id=1679, prompt="Q", mask=False))[0] == \
        "mask setting changed since the model run (re-run with --force)"
    assert task_state(p, Task(id="four", patient_id=1679, prompt="new"))[0] == \
        "prompt changed since the model run (re-run with --force)"


def test_status_shows_mismatch(tmp_path, monkeypatch, capsys):
    setup(tmp_path, monkeypatch)
    (tmp_path / "tasks" / "a.yaml").write_text("- {id: four, patient_id: 1680, prompt: Q}\n", encoding="utf-8")
    assert main(["status"]) == 0
    out = capsys.readouterr().out
    assert "patient changed since the model run" in out and "0 of 1 ready" in out


def test_task_state_reads_bom_ideal_as_empty(tmp_path, monkeypatch):
    p = setup(tmp_path, monkeypatch)
    (p.runs_dir / "four" / "ideal.md").write_bytes("\ufeff\r\n".encode("utf-8"))
    assert task_state(p, T["four"])[0] == "needs ideal.md"


CRED_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE")


def test_run_without_credentials_exits_4(tmp_path, monkeypatch, capsys):
    from pairwise.runner import CREDENTIALS_MESSAGE
    setup(tmp_path, monkeypatch)
    for v in CRED_VARS:
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr("pairwise.runner._profile_on_disk", lambda: False)
    monkeypatch.setattr("pairwise.runner.run_tasks", lambda *a, **k: pytest.fail("must not run"))
    assert main(["run"]) == 4
    err = capsys.readouterr().err
    assert err.strip() == f"error: {CREDENTIALS_MESSAGE}"
    assert CREDENTIALS_MESSAGE.startswith("no Anthropic credentials. Set ANTHROPIC_API_KEY (PowerShell: ")


def test_run_auth_failure_from_sdk_exits_4(tmp_path, monkeypatch, capsys):
    from pairwise.runner import CREDENTIALS_MESSAGE, MissingCredentials
    setup(tmp_path, monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")

    def boom(*a, **k):
        raise MissingCredentials(CREDENTIALS_MESSAGE)
    monkeypatch.setattr("pairwise.runner.run_tasks", boom)
    assert main(["run"]) == 4
    assert capsys.readouterr().err.strip() == f"error: {CREDENTIALS_MESSAGE}"


def test_build_bad_model_json_exits_2(tmp_path, monkeypatch, capsys):
    p = setup(tmp_path, monkeypatch)
    (p.runs_dir / "four" / "model.json").write_text("{not json", encoding="utf-8")
    assert main(["build"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("error:") and len(err.strip().splitlines()) == 1


def test_build_model_json_missing_field_exits_2(tmp_path, monkeypatch, capsys):
    p = setup(tmp_path, monkeypatch)
    write_json(p.runs_dir / "four" / "model.json", {"task": T["four"].to_dict()})
    monkeypatch.setattr("pairwise.charts.load_chart_problems", lambda db, pid: [])
    assert main(["build"]) == 2
    assert capsys.readouterr().err.startswith("error:")


def test_build_task_error_exits_2(tmp_path, monkeypatch, capsys):
    from pairwise.tasks import TaskError
    setup(tmp_path, monkeypatch)

    def boom(*a, **k):
        raise TaskError("x.yaml entry 1: bad")
    monkeypatch.setattr("pairwise.build.build_site", boom)
    assert main(["build"]) == 2
    assert "x.yaml entry 1" in capsys.readouterr().err


def test_export_bad_ratings_json_exits_2(tmp_path, monkeypatch, capsys):
    p = setup(tmp_path, monkeypatch)
    write_json(p.key_path, {"tasks": {}})
    p.ratings_path.write_text("{not json", encoding="utf-8")
    assert main(["export"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("error:") and "_ratings.json" in err and len(err.strip().splitlines()) == 1


def test_export_key_error_exits_2(tmp_path, monkeypatch, capsys):
    p = setup(tmp_path, monkeypatch)
    write_json(p.key_path, {"tasks": {}})
    write_json(p.ratings_path, {"documents": []})

    def boom(*a, **k):
        raise KeyError("tasks")
    monkeypatch.setattr("pairwise.export.rows_from", boom)
    assert main(["export"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("error:") and len(err.strip().splitlines()) == 1


def test_export_bad_key_json_exits_2(tmp_path, monkeypatch, capsys):
    p = setup(tmp_path, monkeypatch)
    p.key_path.write_text("{oops", encoding="utf-8")
    write_json(p.ratings_path, {"documents": []})
    assert main(["export"]) == 2
    assert "key.json" in capsys.readouterr().err


@pytest.mark.parametrize("n", ["0", "-5"])
def test_max_tokens_must_be_positive(n, capsys):
    with pytest.raises(SystemExit) as e:
        build_parser().parse_args(["run", "--max-tokens", n])
    assert e.value.code == 2
    assert "max-tokens" in capsys.readouterr().err


def test_every_option_has_help():
    import argparse
    parser = build_parser()
    sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    for name, p in sub.choices.items():
        for a in p._actions:
            if not isinstance(a, argparse._HelpAction):
                assert a.help, f"{name} {a.option_strings} has no help"


def test_status_bad_model_json_exits_2(tmp_path, monkeypatch, capsys):
    p = setup(tmp_path, monkeypatch)
    (p.runs_dir / "four" / "model.json").write_text("{not json", encoding="utf-8")
    assert main(["status"]) == 2
    assert "model.json is not valid JSON" in capsys.readouterr().err
