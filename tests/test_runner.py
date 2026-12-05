import json

import pytest

from pairwise.io import read_json
from pairwise.runner import (BUDGET_MESSAGE, DEFAULT_EFFORT, DEFAULT_MODEL, FALLBACK_BETA,
                             RunFailed, RunSettings, resolve_settings, run_task, run_tasks)
from pairwise.tasks import Task
from tests.conftest import CHRONIC_1679, FakeClient, block, response

PROBLEMS = [{"display_name": n, "source": "chart_history"} for n in CHRONIC_1679]
TASK = Task(id="t-1679", patient_id=1679, prompt="What matters for the RUQ workup?")


def tool_use(id_, name, **args):
    return block("tool_use", id=id_, name=name, input=args)


def text(t):
    return block("text", text=t)


def test_normal_run_masks_results_and_records_trace(fake_ehr):
    client = FakeClient([
        response("tool_use", text("Looking."), tool_use("tu1", "open_chart", patient_id=1679)),
        response("end_turn", text("She is pregnant; ultrasound first.")),
    ])
    rec = run_task(TASK, ehr=fake_ehr, client=client, chart_problems=PROBLEMS, settings=RunSettings())
    assert rec["final_text"] == "She is pregnant; ultrasound first."
    assert rec["tool_calls_used"] == 1 and rec["budget_exhausted"] is False
    call = rec["turns"][0]["tool_calls"][0]
    assert call["name"] == "open_chart" and call["is_error"] is False
    assert call["result"]["active_problems"] == PROBLEMS
    first = client.requests[0]
    assert first["model"] == DEFAULT_MODEL
    assert first["output_config"] == {"effort": DEFAULT_EFFORT}
    assert first["betas"] == [FALLBACK_BETA] and first["fallbacks"] == "default"
    assert "tool_choice" not in first and "thinking" not in first
    assert [t["name"] for t in first["tools"]][:2] == ["search_patients", "open_chart"]
    assert first["messages"][0]["content"].startswith("Patient ID: 1679")
    sent = client.requests[1]["messages"][2]["content"][0]
    assert sent["type"] == "tool_result" and sent["tool_use_id"] == "tu1"
    assert "icd10_code" not in sent["content"]


def test_tool_errors_go_back_to_the_model(fake_ehr):
    client = FakeClient([
        response("tool_use", tool_use("tu1", "submit_diagnosis", patient_id=1)),
        response("end_turn", text("Answer.")),
    ])
    rec = run_task(TASK, ehr=fake_ehr, client=client, chart_problems=PROBLEMS, settings=RunSettings())
    assert rec["turns"][0]["tool_calls"][0]["is_error"] is True
    assert client.requests[1]["messages"][2]["content"][0]["is_error"] is True


def test_simulator_error_payload_is_marked_error(fake_ehr):
    client = FakeClient([
        response("tool_use", tool_use("tu1", "view_encounter_detail", encounter_id=1)),
        response("end_turn", text("Answer.")),
    ])
    rec = run_task(TASK, ehr=fake_ehr, client=client, chart_problems=PROBLEMS, settings=RunSettings())
    assert rec["turns"][0]["tool_calls"][0] == {**rec["turns"][0]["tool_calls"][0],
                                                "result": {"error": "Encounter not found"}, "is_error": True}


def test_budget_forces_a_final_answer(fake_ehr):
    client = FakeClient([
        response("tool_use", tool_use("a", "open_chart", patient_id=1679)),
        response("tool_use", tool_use("b", "view_encounters", patient_id=1679)),
        response("end_turn", text("Final.")),
    ])
    rec = run_task(TASK, ehr=fake_ehr, client=client, chart_problems=PROBLEMS,
                   settings=RunSettings(tool_budget=2))
    assert rec["budget_exhausted"] is True and rec["final_text"] == "Final."
    last = client.requests[2]
    assert last["tool_choice"] == {"type": "none"}
    assert last["messages"][-1]["content"][-1] == {"type": "text", "text": BUDGET_MESSAGE}


def test_refusal_fails_the_run(fake_ehr):
    client = FakeClient([response("refusal")])
    with pytest.raises(RunFailed, match="refus"):
        run_task(TASK, ehr=fake_ehr, client=client, chart_problems=PROBLEMS, settings=RunSettings())


def test_fallback_and_truncation_are_recorded(fake_ehr):
    client = FakeClient([response("max_tokens", text("Partial"), model="claude-opus-4-8",
                                  iterations=[block("fallback_message")])])
    rec = run_task(TASK, ehr=fake_ehr, client=client, chart_problems=PROBLEMS, settings=RunSettings())
    assert rec["fallback_used"] is True and rec["served_by"] == ["claude-opus-4-8"]
    assert rec["truncated"] is True


def test_no_fallbacks_uses_plain_endpoint(fake_ehr):
    client = FakeClient([response("end_turn", text("A."))])
    run_task(TASK, ehr=fake_ehr, client=client, chart_problems=PROBLEMS, settings=RunSettings(fallbacks=False))
    assert "betas" not in client.requests[0] and "fallbacks" not in client.requests[0]


def test_resolve_settings_precedence():
    task = Task(id="x", patient_id=1, prompt="p", model="m-task", effort="low")
    s = resolve_settings(task, {"effort": "max", "model": None})
    assert (s.model, s.effort, s.max_tokens) == ("m-task", "max", 16000)


def test_run_tasks_skips_existing_and_records_failures(tmp_path, fake_ehr, monkeypatch):
    monkeypatch.setattr("pairwise.runner.load_chart_problems", lambda db, pid: PROBLEMS)
    done = Task(id="done", patient_id=1679, prompt="p")
    bad = Task(id="bad", patient_id=1679, prompt="p")
    good = Task(id="good", patient_id=1679, prompt="p")
    (tmp_path / "done").mkdir()
    (tmp_path / "done" / "model.json").write_text("{}", encoding="utf-8")
    client = FakeClient([response("refusal"), response("end_turn", text("Fine."))])
    summary = run_tasks([done, bad, good], runs_dir=tmp_path, ehr=fake_ehr, client=client,
                        db_path=tmp_path / "x.db", log=lambda *_: None)
    assert summary == {"ran": ["good"], "skipped": ["done"], "failed": ["bad"]}
    assert read_json(tmp_path / "good" / "model.json")["final_text"] == "Fine."
    assert "RunFailed" in read_json(tmp_path / "bad" / "error.json")["error"]
    json.dumps(read_json(tmp_path / "good" / "model.json"))


class RaisingClient(FakeClient):
    """Scripted responses; an exception in the script is raised instead of returned."""

    def _create(self, **kw):
        resp = super()._create(**kw)
        if isinstance(resp, BaseException):
            raise resp
        return resp


def test_api_error_mid_run_keeps_the_trace(fake_ehr):
    import anthropic
    import httpx

    err = anthropic.APIConnectionError(request=httpx.Request("POST", "https://x"))
    client = RaisingClient([
        response("tool_use", tool_use("tu1", "open_chart", patient_id=1679)),
        err,
    ])
    with pytest.raises(RunFailed, match="API error") as e:
        run_task(TASK, ehr=fake_ehr, client=client, chart_problems=PROBLEMS, settings=RunSettings())
    assert e.value.__cause__ is err
    rec = e.value.record
    assert rec is not None and len(rec["turns"]) == 1
    assert rec["turns"][0]["tool_calls"][0]["name"] == "open_chart"
    assert rec["tool_calls_used"] == 1


def test_api_error_run_is_recorded_with_trace(tmp_path, fake_ehr, monkeypatch):
    import anthropic
    import httpx

    monkeypatch.setattr("pairwise.runner.load_chart_problems", lambda db, pid: PROBLEMS)
    client = RaisingClient([
        response("tool_use", tool_use("tu1", "open_chart", patient_id=1679)),
        anthropic.APIConnectionError(request=httpx.Request("POST", "https://x")),
    ])
    summary = run_tasks([TASK], runs_dir=tmp_path, ehr=fake_ehr, client=client,
                        db_path=tmp_path / "x.db", log=lambda *_: None)
    assert summary["failed"] == [TASK.id]
    err = read_json(tmp_path / TASK.id / "error.json")
    assert "API error" in err["error"] and err["record"]["turns"]


def test_calls_beyond_budget_are_not_counted(fake_ehr):
    client = FakeClient([
        response("tool_use", tool_use("a", "open_chart", patient_id=1679),
                 tool_use("b", "view_encounters", patient_id=1679),
                 tool_use("c", "view_medications", patient_id=1679)),
        response("end_turn", text("Final.")),
    ])
    rec = run_task(TASK, ehr=fake_ehr, client=client, chart_problems=PROBLEMS,
                   settings=RunSettings(tool_budget=2))
    assert rec["tool_calls_used"] == 2 and rec["budget_exhausted"] is True
    calls = rec["turns"][0]["tool_calls"]
    assert [c["is_error"] for c in calls] == [False, False, True]
    assert calls[2]["result"] == {"error": "Tool budget exhausted."}
    assert [n for n, _ in fake_ehr.calls] == ["open_chart", "view_encounters"]


def test_pause_turn_continues_the_loop(fake_ehr):
    paused = response("pause_turn", text("Thinking..."))
    client = FakeClient([paused, response("end_turn", text("Done."))])
    rec = run_task(TASK, ehr=fake_ehr, client=client, chart_problems=PROBLEMS, settings=RunSettings())
    assert rec["final_text"] == "Done."
    assert [t["stop_reason"] for t in rec["turns"]] == ["pause_turn", "end_turn"]
    second = client.requests[1]["messages"]
    assert len(second) == 2 and second[-1] == {"role": "assistant", "content": paused.content}
    assert "tool_choice" not in client.requests[1]
    assert rec["tool_calls_used"] == 0


def test_auth_type_error_stops_the_batch(tmp_path, fake_ehr, monkeypatch):
    from pairwise.runner import CREDENTIALS_MESSAGE, MissingCredentials

    monkeypatch.setattr("pairwise.runner.load_chart_problems", lambda db, pid: PROBLEMS)
    client = RaisingClient([TypeError('"Could not resolve authentication method. Expected one of api_key, '
                                      'auth_token, or credentials to be set."')])
    other = Task(id="other", patient_id=1679, prompt="p")
    with pytest.raises(MissingCredentials) as e:
        run_tasks([TASK, other], runs_dir=tmp_path, ehr=fake_ehr, client=client,
                  db_path=tmp_path / "x.db", log=lambda *_: None)
    assert str(e.value) == CREDENTIALS_MESSAGE
    assert len(client.requests) == 1  # the second task never ran


def test_other_type_errors_still_raise(tmp_path, fake_ehr, monkeypatch):
    monkeypatch.setattr("pairwise.runner.load_chart_problems", lambda db, pid: PROBLEMS)
    client = RaisingClient([TypeError("unexpected keyword argument 'foo'")])
    with pytest.raises(TypeError, match="foo"):
        run_tasks([TASK], runs_dir=tmp_path, ehr=fake_ehr, client=client,
                  db_path=tmp_path / "x.db", log=lambda *_: None)


CRED_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE")


@pytest.mark.parametrize("var", CRED_VARS)
def test_has_credentials_from_env(monkeypatch, var):
    from pairwise.runner import has_credentials
    for v in CRED_VARS:
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr("pairwise.runner._profile_on_disk", lambda: False)
    assert has_credentials() is False
    monkeypatch.setenv(var, "x")
    assert has_credentials() is True


def test_has_credentials_from_saved_login(monkeypatch):
    from pairwise.runner import has_credentials
    for v in CRED_VARS:
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr("pairwise.runner._profile_on_disk", lambda: True)
    assert has_credentials() is True
