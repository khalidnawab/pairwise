import http.client
import json
import re
import shutil
import sqlite3
import subprocess
import threading
import time
from pathlib import Path

import pytest
import yaml

from pairwise.config import Paths
from pairwise.io import write_json
from pairwise.masking import is_outcome_type
from pairwise.studio import STUDIO_FILE, Studio, StudioError, make_server
from pairwise.tasks import load_tasks
from tests.conftest import CHRONIC_1679, FakeClient, block, response

PROBLEMS = [{"display_name": n, "source": "chart_history"} for n in CHRONIC_1679]
PAGE = Path(__file__).parent.parent / "pairwise" / "page" / "studio.html"


def make_db(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE longitudinal_patients (patient_id INTEGER, profile TEXT, age INTEGER, sex TEXT, "
                "insurance TEXT, num_encounters INTEGER, primary_diagnoses TEXT)")
    con.execute("CREATE TABLE longitudinal_encounters (patient_id INTEGER, encounter_date TEXT, chief_complaint TEXT)")
    con.execute("INSERT INTO longitudinal_patients VALUES (1679, ?, 28, 'F', 'PPO', 2, ?)",
                (json.dumps({"chronic_conditions": CHRONIC_1679}), json.dumps(["Acute cholecystitis"])))
    con.executemany("INSERT INTO longitudinal_encounters VALUES (1679, ?, ?)",
                    [("2020-11-15", "Fever after deli meats"), ("2020-12-15", "RUQ pain after fatty meal")])
    con.commit()
    con.close()


@pytest.fixture
def paths(tmp_path, monkeypatch):
    monkeypatch.setattr("pairwise.charts.load_chart_problems", lambda db, pid: PROBLEMS)
    monkeypatch.setattr("pairwise.runner.load_chart_problems", lambda db, pid: PROBLEMS)
    p = Paths(tmp_path)
    make_db(p.sim_db)
    return p


def answer_client():
    return FakeClient([
        response("tool_use", block("tool_use", id="t1", name="open_chart", input={"patient_id": 1679})),
        response("end_turn", block("text", text="She is pregnant; ultrasound first.")),
    ])


@pytest.fixture
def studio(paths, fake_ehr):
    return Studio(paths, ehr_factory=lambda: fake_ehr, client_factory=answer_client)


def wait_job(studio, task_id, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        job = studio.job(task_id)
        if job["status"] != "running":
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_patients_hide_diagnoses_unless_revealed(studio):
    [p] = studio.patients()
    assert p["id"] == 1679 and p["chronic"] == CHRONIC_1679
    assert p["last_cc"] == "RUQ pain after fatty meal" and p["last_date"] == "2020-12-15"
    assert "diagnoses" not in p
    assert studio.patients(reveal=True)[0]["diagnoses"] == ["Acute cholecystitis"]


def test_chart_masked_and_revealed(studio):
    masked = studio.chart(1679)
    secs = [s for e in masked["encounters"] for s in e["sections"]]
    assert secs and not any(is_outcome_type(s["section_type"]) for s in secs)
    assert masked["problems"] == PROBLEMS and masked["revealed"] is False

    full = studio.chart(1679, reveal=True)
    secs = [s for e in full["encounters"] for s in e["sections"]]
    hidden = [s for s in secs if s["hidden"]]
    assert hidden and all(is_outcome_type(s["section_type"]) for s in hidden)
    assert any(p["hidden"] and p.get("icd10_code") for p in full["problems"])
    assert [p for p in full["problems"] if not p["hidden"]] == [{**p, "hidden": False} for p in PROBLEMS]


def test_save_task_creates_and_updates_studio_file(studio, paths):
    d = studio.save_task({"create": True, "patient_id": 1679, "prompt": "  Any drug interactions?  ", "effort": "medium"})
    tid = d["task"]["id"]
    assert tid == "any-drug-interactions-1679" and d["editable"] and d["state"]["label"] == "not run"
    [t] = load_tasks(paths.tasks_dir)
    assert (t.id, t.prompt, t.effort) == (tid, "Any drug interactions?", "medium")
    studio.save_task({"id": tid, "patient_id": 1679, "prompt": "Any interactions with her opioids?"})
    [t] = load_tasks(paths.tasks_dir)
    assert t.prompt == "Any interactions with her opioids?" and t.effort is None
    assert studio.suggest_id("Any drug interactions", 1679) == "any-drug-interactions-1679-2"


def test_save_task_refusals(studio, paths):
    paths.tasks_dir.mkdir(parents=True)
    (paths.tasks_dir / "mine.yaml").write_text("- id: handwritten\n  patient_id: 1679\n  prompt: hi\n", encoding="utf-8")
    with pytest.raises(StudioError) as e:
        studio.save_task({"id": "handwritten", "patient_id": 1679, "prompt": "x"})
    assert e.value.status == 409 and "mine.yaml" in str(e.value)
    with pytest.raises(StudioError):
        studio.save_task({"id": "Bad Id", "patient_id": 1679, "prompt": "x"})
    with pytest.raises(StudioError):
        studio.save_task({"patient_id": 0, "prompt": "x"})
    with pytest.raises(StudioError):
        studio.save_task({"patient_id": 1679, "prompt": "   "})
    studio.save_task({"create": True, "id": "dup", "patient_id": 1679, "prompt": "x"})
    with pytest.raises(StudioError) as e:
        studio.save_task({"create": True, "id": "dup", "patient_id": 1679, "prompt": "y"})
    assert e.value.status == 409
    assert not (paths.tasks_dir / STUDIO_FILE).read_text(encoding="utf-8").count("prompt: y")


def test_run_then_ideal_makes_task_ready(studio, paths):
    tid = studio.save_task({"create": True, "patient_id": 1679, "prompt": "RUQ pain workup?"})["task"]["id"]
    studio.start_run(tid)
    job = wait_job(studio, tid)
    assert job["status"] == "done", job
    assert any(e["kind"] == "tool" and e["name"] == "open_chart" for e in job["events"])
    d = studio.get_task(tid)
    assert d["run"]["final_text"] == "She is pregnant; ultrasound first."
    assert d["run"]["tool_calls"][0]["name"] == "open_chart"
    assert d["state"]["label"] == "needs your response"
    with pytest.raises(StudioError):
        studio.start_run(tid)  # already has a run; needs force
    d = studio.save_ideal(tid, "Pregnant:\r\nultrasound first, as an AI would say")
    assert (paths.runs_dir / tid / "ideal.md").read_bytes() == b"Pregnant:\nultrasound first, as an AI would say\n"
    assert d["state"]["label"] == "ready"
    assert any("as an ai" in w.lower() for w in d["warnings"])
    # changing the prompt makes the run stale
    d = studio.save_task({"id": tid, "patient_id": 1679, "prompt": "Something else?"})
    assert d["state"]["label"] == "needs re-run"


def test_failed_run_is_reported(paths, fake_ehr):
    def boom():
        return FakeClient([])  # runs out of responses -> AssertionError inside the run
    s = Studio(paths, ehr_factory=lambda: fake_ehr, client_factory=boom)
    tid = s.save_task({"create": True, "patient_id": 1679, "prompt": "q"})["task"]["id"]
    s.start_run(tid)
    job = wait_job(s, tid)
    assert job["status"] == "failed" and job["error"]


def test_run_needs_credentials(paths, fake_ehr):
    s = Studio(paths, ehr_factory=lambda: fake_ehr, client_factory=answer_client, has_credentials=lambda: False)
    tid = s.save_task({"create": True, "patient_id": 1679, "prompt": "q"})["task"]["id"]
    with pytest.raises(StudioError) as e:
        s.start_run(tid)
    assert e.value.status == 409 and ".env" in str(e.value)


def test_build_from_studio(studio, paths):
    tid = studio.save_task({"create": True, "patient_id": 1679, "prompt": "RUQ pain workup?"})["task"]["id"]
    studio.start_run(tid)
    wait_job(studio, tid)
    studio.save_ideal(tid, "Ultrasound first.")
    r = studio.build()
    assert r["built"] == [tid] and paths.page_path.exists()


# ---------- HTTP ----------
@pytest.fixture
def server(studio):
    srv = make_server(studio, port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


def call(srv, method, path, body=None, headers=None, host=None):
    port = srv.server_address[1]
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    h = {"Host": host or f"127.0.0.1:{port}"}
    if body is not None:
        h["Content-Type"] = "application/json"
    h.update(headers or {})
    conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
    r = conn.getresponse()
    data = r.read()
    conn.close()
    return r.status, data


def test_http_serves_page_and_api(server):
    status, data = call(server, "GET", "/")
    assert status == 200 and b"Pairwise Studio" in data
    status, data = call(server, "GET", "/api/patients")
    assert status == 200 and json.loads(data)[0]["id"] == 1679
    status, data = call(server, "POST", "/api/tasks", {"create": True, "patient_id": 1679, "prompt": "q?"},
                        {"X-Pairwise-Studio": "1", "Origin": f"http://127.0.0.1:{server.server_address[1]}"})
    assert status == 200, data
    status, data = call(server, "GET", "/api/tasks")
    assert [t["id"] for t in json.loads(data)] == ["q-1679"]
    status, data = call(server, "GET", "/api/tasks/nope")
    assert status == 404
    status, _ = call(server, "GET", "/preview")
    assert status == 404


def test_http_blocks_cross_site_and_rebinding(server):
    body = {"create": True, "patient_id": 1679, "prompt": "q?"}
    assert call(server, "POST", "/api/tasks", body)[0] == 403  # no custom header
    assert call(server, "POST", "/api/tasks", body, {"X-Pairwise-Studio": "1", "Origin": "https://evil.example"})[0] == 403
    assert call(server, "GET", "/api/patients", host="evil.example:8765")[0] == 403


def test_page_is_safe_and_parses(tmp_path):
    text = PAGE.read_text(encoding="utf-8")
    assert "innerHTML" not in text
    assert not re.search(r'(src|href)\s*=\s*"https?://', text)
    if shutil.which("node"):
        scripts = re.findall(r"<script>(.*?)</script>", text, re.S)
        js = tmp_path / "studio.js"
        js.write_text(scripts[0], encoding="utf-8")
        subprocess.run(["node", "--check", str(js)], check=True)


def test_unknown_patient_is_rejected(studio):
    with pytest.raises(StudioError, match="no patient 99999"):
        studio.save_task({"patient_id": 99999, "prompt": "q"})


def test_template_entries_are_not_editable(studio, paths):
    paths.tasks_dir.mkdir(parents=True)
    (paths.tasks_dir / STUDIO_FILE).write_text("- id: tpl\n  patient_ids: [1679]\n  prompt: hi\n", encoding="utf-8")
    [t] = studio.list_tasks()
    assert t["id"] == "tpl-1679" and t["editable"] is False
    with pytest.raises(StudioError, match="template"):
        studio.save_task({"id": "tpl-1679", "patient_id": 1679, "prompt": "changed"})


def test_id_clash_with_another_file_leaves_studio_file_untouched(studio, paths):
    studio.save_task({"create": True, "id": "mine", "patient_id": 1679, "prompt": "q"})
    before = (paths.tasks_dir / STUDIO_FILE).read_bytes()
    (paths.tasks_dir / "other.yaml").write_text("- id: taken\n  patient_id: 1679\n  prompt: hi\n", encoding="utf-8")
    with pytest.raises(StudioError):
        studio.save_task({"create": True, "id": "taken", "patient_id": 1679, "prompt": "q"})
    assert (paths.tasks_dir / STUDIO_FILE).read_bytes() == before
    assert not list(paths.tasks_dir.glob("*.tmp"))


def test_failed_rerun_is_flagged_as_newer(paths, fake_ehr):
    clients = iter([answer_client(), FakeClient([response("refusal", block("text", text=""))])])
    s = Studio(paths, ehr_factory=lambda: fake_ehr, client_factory=lambda: next(clients))
    tid = s.save_task({"create": True, "patient_id": 1679, "prompt": "q"})["task"]["id"]
    s.start_run(tid)
    assert wait_job(s, tid)["status"] == "done"
    time.sleep(0.05)
    s.start_run(tid, force=True)
    assert wait_job(s, tid)["status"] == "failed"
    d = s.get_task(tid)
    assert d["run"]["final_text"] and d["error"]["newer"] is True
