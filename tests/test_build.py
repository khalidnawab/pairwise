import re

import pytest

from pairwise.build import (ALLOWED_TASK_FIELDS, PLACEHOLDER, build_site, check_blind, model_slot,
                            render_page, self_id_warnings, task_version)
from pairwise.config import Paths
from pairwise.io import read_json, write_json
from pairwise.tasks import Task
from tests.conftest import CHRONIC_1679

PROBLEMS = [{"display_name": n, "source": "chart_history"} for n in CHRONIC_1679]


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr("pairwise.charts.load_chart_problems", lambda db, pid: PROBLEMS)
    return Paths(tmp_path)


def add_run(paths, task, model_text, ideal=None, model="claude-opus-5-5"):
    d = paths.runs_dir / task.id
    write_json(d / "model.json", {"task": task.to_dict(), "settings": {"model": model},
                                  "final_text": model_text, "served_by": [model]})
    if ideal is not None:
        (d / "ideal.md").write_text(ideal, encoding="utf-8")


def payload_of(html):
    m = re.search(r'<script id="payload" type="application/json">(.*?)</script>', html, re.S)
    import json
    return json.loads(m.group(1))


def test_version_and_slot_are_stable():
    assert task_version("p", "a", "b") == task_version("p", "a", "b")
    assert task_version("p", "a", "b") != task_version("p", "a", "c")
    assert len(task_version("p", "a", "b")) == 12
    assert model_slot("t-1") == model_slot("t-1")
    assert {model_slot(f"t-{i}") for i in range(40)} == {1, 2}


def test_build_places_responses_by_slot_and_writes_key(root, fake_ehr):
    tasks = [Task(id=f"t-{i}", patient_id=1679, prompt=f"Q{i}") for i in range(6)]
    for t in tasks:
        add_run(root, t, f"MODEL ANSWER {t.id}", f"OWNER ANSWER {t.id}")
    result = build_site(root, tasks, fake_ehr, now="2026-12-04T00:00:00+00:00")
    assert result.built == [t.id for t in tasks] and result.skipped == []
    html = root.page_path.read_text(encoding="utf-8")
    data = payload_of(html)
    key = read_json(root.key_path)["tasks"]
    for t in data["tasks"]:
        assert tuple(t) == ALLOWED_TASK_FIELDS
        slot = key[t["id"]]["versions"][t["version"]]["model_slot"]
        assert key[t["id"]]["latest"] == t["version"]
        assert t[f"response_{slot}"] == f"MODEL ANSWER {t['id']}"
        assert t[f"response_{3 - slot}"] == f"OWNER ANSWER {t['id']}"
    assert set(data["charts"]) == {"1679"}


def test_page_is_blind(root, fake_ehr):
    t = Task(id="t-1", patient_id=1679, prompt="Q")
    add_run(root, t, "A", "B", model="claude-opus-5-5")
    build_site(root, [t], fake_ehr)
    html = root.page_path.read_text(encoding="utf-8")
    assert "claude-opus-5-5" not in html
    assert "model_slot" not in html and "served_by" not in html
    assert PLACEHOLDER not in html


def test_key_keeps_old_versions(root, fake_ehr):
    t = Task(id="t-1", patient_id=1679, prompt="Q")
    add_run(root, t, "A", "B")
    build_site(root, [t], fake_ehr)
    v1 = read_json(root.key_path)["tasks"]["t-1"]["latest"]
    (root.runs_dir / "t-1" / "ideal.md").write_text("B, edited", encoding="utf-8")
    build_site(root, [t], fake_ehr)
    entry = read_json(root.key_path)["tasks"]["t-1"]
    assert entry["latest"] != v1 and set(entry["versions"]) == {v1, entry["latest"]}


def test_skips_with_reasons(root, fake_ehr):
    tasks = [Task(id="no-run", patient_id=1679, prompt="Q"), Task(id="no-ideal", patient_id=1679, prompt="Q"),
             Task(id="empty", patient_id=1679, prompt="Q"), Task(id="changed", patient_id=1679, prompt="new Q"),
             Task(id="ok", patient_id=1679, prompt="Q")]
    add_run(root, tasks[1], "A")
    add_run(root, tasks[2], "A", "   ")
    add_run(root, Task(id="changed", patient_id=1679, prompt="old Q"), "A", "B")
    add_run(root, tasks[4], "A", "B")
    result = build_site(root, tasks, fake_ehr)
    assert result.built == ["ok"]
    assert dict(result.skipped) == {"no-run": "no model run yet", "no-ideal": "no ideal.md yet",
                                    "empty": "ideal.md is empty",
                                    "changed": "prompt changed since the model run (re-run with --force)"}


def test_nothing_ready_writes_no_page(root, fake_ehr):
    result = build_site(root, [Task(id="x", patient_id=1679, prompt="Q")], fake_ehr)
    assert result.built == [] and result.out_path is None and not root.page_path.exists()


def test_render_page_escapes_script_breakouts(tmp_path):
    tpl = tmp_path / "t.html"
    tpl.write_text(f'<script id="payload" type="application/json">{PLACEHOLDER}</script>', encoding="utf-8")
    html = render_page({"tasks": [{"x": "</script><img src=x onerror=alert(1)>&"}]}, tpl)
    assert "</script><img" not in html and "\\u003c/script\\u003e" in html


def test_check_blind_rejects_extra_fields():
    with pytest.raises(ValueError):
        check_blind({"schema": 1, "built_at": "", "charts": {}, "tasks": [{**dict.fromkeys(ALLOWED_TASK_FIELDS, ""), "model": "x"}]})


def test_self_id_warnings():
    assert self_id_warnings("t", "model response", "As an AI language model, I searched the tools.")
    assert self_id_warnings("t", "ideal.md", "Ultrasound first; avoid CT in pregnancy.") == []
