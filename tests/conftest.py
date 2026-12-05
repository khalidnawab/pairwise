from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

FIXTURE = Path(__file__).parent / "fixtures" / "sim_patient_1679.json"
CHRONIC_1679 = ["Chronic lower back pain", "Otosclerosis", "Thyroid nodule with suspicious sonographic features"]


@pytest.fixture(scope="session")
def sim_fx() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


class FakeEHR:
    """Answers tool calls from the recorded patient-1679 fixture."""

    def __init__(self, fx: dict):
        self.fx = fx
        self.calls: list[tuple[str, dict]] = []

    def tool_definitions(self) -> list[dict]:
        from pairwise.ehr import READ_ONLY_TOOLS

        by_name = {t["name"]: t for t in self.fx["tool_definitions"]}
        return [by_name[n] for n in READ_ONLY_TOOLS]

    def call(self, name: str, arguments: dict):
        from pairwise.ehr import EHRToolError

        self.calls.append((name, dict(arguments)))
        fx = self.fx
        if name == "open_chart":
            return copy.deepcopy(fx["open_chart"])
        if name == "view_encounters":
            return copy.deepcopy(fx["view_encounters"])
        if name == "view_encounter_detail":
            d = fx["view_encounter_detail"].get(str(arguments.get("encounter_id")))
            return copy.deepcopy(d) if d else {"error": "Encounter not found"}
        if name == "view_results":
            return copy.deepcopy(fx["view_results"][arguments["result_type"]])
        if name == "view_medications":
            return copy.deepcopy(fx["view_medications"])
        if name == "view_problem_list":
            return copy.deepcopy(fx["view_problem_list"])
        if name == "search_chart":
            return copy.deepcopy(fx["search_chart_oxycodone"])
        raise EHRToolError(f"Tool {name!r} is not available.")


@pytest.fixture
def fake_ehr(sim_fx) -> FakeEHR:
    return FakeEHR(sim_fx)


def block(type_: str, **kw) -> SimpleNamespace:
    return SimpleNamespace(type=type_, **kw)


def response(stop_reason: str, *blocks, model: str = "claude-opus-5-5", iterations=None) -> SimpleNamespace:
    usage = SimpleNamespace(input_tokens=100, output_tokens=20, cache_read_input_tokens=0,
                            cache_creation_input_tokens=0, iterations=iterations)
    return SimpleNamespace(stop_reason=stop_reason, content=list(blocks), model=model, usage=usage)


class FakeClient:
    """Stands in for anthropic.Anthropic: returns scripted responses, records requests."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests: list[dict] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        snap = dict(kw)
        snap["messages"] = [dict(m) for m in kw["messages"]]
        self.requests.append(snap)
        if not self.responses:
            raise AssertionError("FakeClient ran out of scripted responses")
        return self.responses.pop(0)
