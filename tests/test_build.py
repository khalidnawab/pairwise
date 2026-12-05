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


def test_version_is_stable():
    assert task_version("p", "a", "b") == task_version("p", "a", "b")
    assert task_version("p", "a", "b") != task_version("p", "a", "c")
    assert len(task_version("p", "a", "b")) == 12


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


# --- response normalisation -------------------------------------------------

def test_normalise_response():
    from pairwise.build import normalise_response
    assert normalise_response("\ufeff# H\r\n\r\nBody  \r\nmore\t\r\n\r\n\r\n") == "# H\n\nBody\nmore"
    assert normalise_response("\n\n  A\rB  \n\n") == "  A\nB"


def test_bom_in_ideal_is_removed_from_the_page(root, fake_ehr):
    t = Task(id="t-1", patient_id=1679, prompt="Q")
    add_run(root, t, "# Heading\n\nModel body")
    (root.runs_dir / "t-1" / "ideal.md").write_bytes("\ufeff# Heading\r\n\r\nOwner body\r\n".encode("utf-8"))
    build_site(root, [t], fake_ehr)
    html = root.page_path.read_text(encoding="utf-8")
    assert "\ufeff" not in html
    task = payload_of(html)["tasks"][0]
    assert sorted((task["response_1"], task["response_2"])) == ["# Heading\n\nModel body", "# Heading\n\nOwner body"]


def test_formatting_differences_do_not_distinguish_responses(root, fake_ehr):
    t = Task(id="t-1", patient_id=1679, prompt="Q")
    add_run(root, t, "\n\nSame text.  \nLine two.\n\n")
    (root.runs_dir / "t-1" / "ideal.md").write_bytes(b"Same text.\r\nLine two.   \r\n\r\n")
    build_site(root, [t], fake_ehr)
    task = payload_of(root.page_path.read_text(encoding="utf-8"))["tasks"][0]
    assert task["response_1"] == task["response_2"] == "Same text.\nLine two."


def test_bom_only_ideal_counts_as_empty(root, fake_ehr):
    t = Task(id="t-1", patient_id=1679, prompt="Q")
    add_run(root, t, "A")
    (root.runs_dir / "t-1" / "ideal.md").write_bytes("\ufeff \r\n".encode("utf-8"))
    assert dict(build_site(root, [t], fake_ehr).skipped) == {"t-1": "ideal.md is empty"}


# --- run/task mismatch --------------------------------------------------------

def test_skips_when_patient_or_mask_changed(root, fake_ehr):
    pat = Task(id="pat", patient_id=1679, prompt="Q")
    msk = Task(id="msk", patient_id=1679, prompt="Q", mask=False)
    add_run(root, Task(id="pat", patient_id=1680, prompt="Q"), "A", "B")
    add_run(root, Task(id="msk", patient_id=1679, prompt="Q", mask=True), "A", "B")
    result = build_site(root, [pat, msk], fake_ehr)
    assert result.built == []
    assert dict(result.skipped) == {
        "pat": "patient changed since the model run (re-run with --force)",
        "msk": "mask setting changed since the model run (re-run with --force)"}


def test_run_mismatch_helper():
    from pairwise.build import run_mismatch
    t = Task(id="t", patient_id=1, prompt="Q")
    assert run_mismatch(t, {"task": t.to_dict()}) is None
    assert run_mismatch(t, {"task": {**t.to_dict(), "prompt": "x"}}).startswith("prompt changed")
    assert run_mismatch(t, {"task": {**t.to_dict(), "patient_id": 2}}).startswith("patient changed")
    assert run_mismatch(t, {"task": {**t.to_dict(), "mask": False}}).startswith("mask setting changed")


# --- key.json ordering, salt and slot stability --------------------------------

def test_key_is_written_before_the_page(root, fake_ehr):
    t = Task(id="t-1", patient_id=1679, prompt="Q")
    add_run(root, t, "A", "B")
    root.page_path.mkdir(parents=True)  # writing the page will fail
    with pytest.raises(OSError):
        build_site(root, [t], fake_ehr)
    assert "t-1" in read_json(root.key_path)["tasks"]


def test_key_has_a_secret_salt_and_slots_stay_stable(root, fake_ehr):
    tasks = [Task(id=f"t-{i}", patient_id=1679, prompt="Q") for i in range(12)]
    for t in tasks:
        add_run(root, t, f"A {t.id}", f"B {t.id}")
    build_site(root, tasks, fake_ehr)
    key1 = read_json(root.key_path)
    assert re.fullmatch(r"[0-9a-f]{32}", key1["salt"])
    slots1 = {i: e["versions"][e["latest"]]["model_slot"] for i, e in key1["tasks"].items()}
    assert slots1 == {t.id: model_slot(t.id, key1["salt"]) for t in tasks}
    for t in tasks:  # new versions of every task
        (root.runs_dir / t.id / "ideal.md").write_text(f"B {t.id}, edited", encoding="utf-8")
    build_site(root, tasks, fake_ehr)
    key2 = read_json(root.key_path)
    assert key2["salt"] == key1["salt"]
    assert {i: e["versions"][e["latest"]]["model_slot"] for i, e in key2["tasks"].items()} == slots1


def test_model_slot_depends_on_salt():
    assert model_slot("t-1", "s") == model_slot("t-1", "s")
    assert {model_slot(f"t-{i}", "s") for i in range(40)} == {1, 2}
    assert [model_slot(f"t-{i}", "a") for i in range(40)] != [model_slot(f"t-{i}", "b") for i in range(40)]


def test_saltless_key_keeps_existing_slots(root, fake_ehr):
    tasks = [Task(id=f"t-{i}", patient_id=1679, prompt="Q") for i in range(20)]
    old = {t.id: {"latest": "old", "versions": {"old": {"model_slot": 1, "model": "m"}}} for t in tasks}
    write_json(root.key_path, {"tasks": old})
    for t in tasks:
        add_run(root, t, f"A {t.id}", f"B {t.id}")
    new = Task(id="brand-new", patient_id=1679, prompt="Q")
    add_run(root, new, "A", "B")
    build_site(root, tasks + [new], fake_ehr)
    key = read_json(root.key_path)
    assert re.fullmatch(r"[0-9a-f]{32}", key["salt"])
    for t in tasks:
        e = key["tasks"][t.id]
        assert e["versions"]["old"] == {"model_slot": 1, "model": "m"}
        assert e["latest"] != "old" and e["versions"][e["latest"]]["model_slot"] == 1
    e = key["tasks"]["brand-new"]
    assert e["versions"][e["latest"]]["model_slot"] == model_slot("brand-new", key["salt"])


# --- warnings -------------------------------------------------------------------

def test_truncated_and_fallback_runs_warn(root, fake_ehr):
    t1, t2 = Task(id="trunc", patient_id=1679, prompt="Q"), Task(id="fb", patient_id=1679, prompt="Q")
    for t, flags in ((t1, {"truncated": True}), (t2, {"fallback_used": True})):
        add_run(root, t, "A", "B")
        rec = read_json(root.runs_dir / t.id / "model.json")
        write_json(root.runs_dir / t.id / "model.json", {**rec, **flags})
    result = build_site(root, [t1, t2], fake_ehr)
    assert result.built == ["trunc", "fb"]
    assert any("trunc" in w and "answer was truncated" in w for w in result.warnings)
    assert any("fb" in w and "answered by a fallback model" in w for w in result.warnings)


@pytest.mark.parametrize("text", [
    "I\u2019m an AI assistant.", "See section_id 42.", "The section id was 7.", "encounter_id 5512",
    "per encounter #10234", "per encounter 10234", "Patient ID 1679 is pregnant."])
def test_self_id_catches_curly_apostrophes_and_id_leakage(text):
    assert self_id_warnings("t", "model response", text)


def test_self_id_ignores_ordinary_clinical_text():
    assert self_id_warnings("t", "model response", "At the encounter on 2024-03-02 she had RUQ pain.") == []
    assert self_id_warnings("t", "model response", "Seen at encounter 2024-03-02 for RUQ pain.") == []
