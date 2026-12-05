import json
import os

import pytest

from pairwise.charts import fetch_chart
from pairwise.config import default_paths, sim_url
from pairwise.ehr import EHRClient
from pairwise.masking import load_chart_problems

pytestmark = [pytest.mark.live,
              pytest.mark.skipif(os.environ.get("PAIRWISE_LIVE") != "1", reason="set PAIRWISE_LIVE=1 with the simulator running")]


def test_live_chart_is_masked():
    paths = default_paths()
    problems = load_chart_problems(paths.sim_db, 1679)
    chart = fetch_chart(EHRClient(sim_url()), 1679, problems)
    assert chart["problems"] == problems
    assert "icd10_code" not in json.dumps(chart)
    assert all(s["section_type"] not in ("assessment", "plan") for e in chart["encounters"] for s in e["sections"])
    assert len(chart["encounters"]) == 8


@pytest.mark.skipif(not os.environ.get("ANTHROPIC_API_KEY"), reason="needs ANTHROPIC_API_KEY")
def test_live_agent_run():
    import anthropic

    from pairwise.runner import RunSettings, run_task
    from pairwise.tasks import Task

    paths = default_paths()
    task = Task(id="live-smoke", patient_id=1679, prompt="List this patient's current home medications.")
    rec = run_task(task, ehr=EHRClient(sim_url()), client=anthropic.Anthropic(),
                   chart_problems=load_chart_problems(paths.sim_db, 1679), settings=RunSettings(effort="low"))
    assert rec["tool_calls_used"] >= 1
    assert "oxycodone" in rec["final_text"].lower()
