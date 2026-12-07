"""Local authoring app: browse charts, write prompts, run the model, write the ideal response.

Runs only on this machine (it needs the API key and the simulator). `Studio` holds the logic and
is tested directly; `make_server` wraps it in a small JSON-over-HTTP server for the page in
pairwise/page/studio.html.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, unquote, urlparse

import yaml

from .build import normalise_response, read_ideal, run_mismatch, self_id_warnings
from .charts import load_or_fetch_chart
from .config import Paths
from .ehr import EHRToolError, EHRUnavailable
from .io import read_json, write_text
from .masking import chart_problems_from_profile, is_outcome_type, load_chart_problems
from .tasks import EFFORTS, ID_RE, Task, TaskError, is_reserved_id, load_task_file, load_tasks, task_files

STUDIO_FILE = "studio.yaml"
PAGE_PATH = Path(__file__).parent / "page" / "studio.html"
MAX_BODY = 2_000_000


class StudioError(Exception):
    """A request the studio refuses; `status` is the HTTP status to answer with."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _json_list(value: Any) -> list:
    if isinstance(value, list):
        return value
    try:
        out = json.loads(value or "[]")
    except (TypeError, ValueError):
        return []
    return out if isinstance(out, list) else []


def slugify(text: str, max_words: int = 5) -> str:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return "-".join(words[:max_words]) or "task"


class Studio:
    def __init__(self, paths: Paths, *, ehr_factory: Callable[[], Any], client_factory: Callable[[], Any],
                 has_credentials: Callable[[], bool] | None = None):
        self.paths = paths
        self.ehr_factory = ehr_factory
        self.client_factory = client_factory
        self.has_credentials = has_credentials or (lambda: True)
        self.jobs: dict[str, dict] = {}
        self._lock = threading.Lock()        # jobs and task-file writes
        self._chart_lock = threading.Lock()  # one chart fetch at a time (they share a cache)
        self._patients: list[dict] | None = None

    # ---------- patients and charts ----------
    def patients(self, reveal: bool = False) -> list[dict]:
        if self._patients is None:
            self._patients = self._load_patients()
        if reveal:
            return self._patients
        return [{k: v for k, v in p.items() if k != "diagnoses"} for p in self._patients]

    def _load_patients(self) -> list[dict]:
        db = self.paths.sim_db
        if not db.exists():
            raise StudioError(f"benchmark database not found: {db}", 500)
        con = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            encs: dict[int, list[tuple[str, str]]] = {}
            for pid, date, cc in con.execute(
                    "SELECT patient_id, encounter_date, chief_complaint FROM longitudinal_encounters "
                    "ORDER BY patient_id, encounter_date DESC"):
                encs.setdefault(pid, []).append((date or "", cc or ""))
            out = []
            for pid, profile, age, sex, insurance, n, primary in con.execute(
                    "SELECT patient_id, profile, age, sex, insurance, num_encounters, primary_diagnoses "
                    "FROM longitudinal_patients ORDER BY patient_id"):
                try:
                    prof = json.loads(profile) if isinstance(profile, str) else (profile or {})
                except ValueError:
                    prof = {}
                e = encs.get(pid, [])
                out.append({
                    "id": pid, "age": age, "sex": sex, "insurance": insurance, "encounters": n or len(e),
                    "chronic": [p["display_name"] for p in chart_problems_from_profile(prof)],
                    "last_date": e[0][0] if e else "", "last_cc": e[0][1] if e else "",
                    "complaints": [cc for _, cc in e if cc],
                    "diagnoses": [str(d) for d in _json_list(primary)],
                })
            return out
        finally:
            con.close()

    def chart(self, patient_id: int, reveal: bool = False) -> dict:
        """The chart as the model sees it, or (reveal) the full chart with hidden parts flagged."""
        with self._chart_lock:
            ehr = self.ehr_factory()
            _, masked = load_or_fetch_chart(self.paths.charts_dir, ehr, self.paths.sim_db, patient_id, True)
            if not reveal:
                return {**masked, "revealed": False}
            _, full = load_or_fetch_chart(self.paths.charts_dir, ehr, self.paths.sim_db, patient_id, False)
        encounters = []
        for e in full.get("encounters", []):
            secs = [{**s, "hidden": is_outcome_type(s.get("section_type"))} for s in e.get("sections", [])]
            encounters.append({**e, "sections": secs})
        visible = {p.get("display_name") for p in masked.get("problems", [])}
        problems = [{**p, "hidden": False} for p in masked.get("problems", [])]
        problems += [{**p, "hidden": True} for p in full.get("problems", []) if p.get("display_name") not in visible]
        return {**full, "masked": True, "revealed": True, "encounters": encounters, "problems": problems}

    # ---------- tasks ----------
    def _tasks(self) -> list[Task]:
        try:
            return load_tasks(self.paths.tasks_dir)
        except TaskError as e:
            raise StudioError(f"task files have an error: {e}", 409)

    def _task_files(self) -> dict[str, str]:
        """task id -> name of the file it is defined in (files with errors are skipped)."""
        out: dict[str, str] = {}
        for f in task_files(self.paths.tasks_dir):
            try:
                for _, t in load_task_file(f):
                    out.setdefault(t.id, f.name)
            except TaskError:
                continue
        return out

    def _editable_ids(self) -> set[str]:
        """Ids of single-patient entries in studio.yaml (template entries expand to many tasks)."""
        path = self.paths.tasks_dir / STUDIO_FILE
        try:
            entries = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else []
        except yaml.YAMLError:
            return set()
        return {e["id"] for e in entries or [] if isinstance(e, dict) and "patient_id" in e and isinstance(e.get("id"), str)} \
            if isinstance(entries, list) else set()

    def _get(self, task_id: str) -> Task:
        for t in self._tasks():
            if t.id == task_id:
                return t
        raise StudioError(f"no task {task_id!r}", 404)

    def state(self, task: Task) -> dict:
        d = self.paths.runs_dir / task.id
        job = self.jobs.get(task.id)
        running = bool(job and job["status"] == "running")
        has_run = (d / "model.json").exists()
        has_error = (d / "error.json").exists()
        mismatch = run_mismatch(task, read_json(d / "model.json")) if has_run else None
        ideal_path = d / "ideal.md"
        has_ideal = ideal_path.exists() and bool(read_ideal(ideal_path))
        if running:
            label = "running"
        elif not has_run:
            label = "run failed" if has_error else "not run"
        elif mismatch:
            label = "needs re-run"
        elif not has_ideal:
            label = "needs your response"
        else:
            label = "ready"
        return {"label": label, "running": running, "has_run": has_run, "has_ideal": has_ideal,
                "mismatch": mismatch}

    def list_tasks(self) -> list[dict]:
        files, editable = self._task_files(), self._editable_ids()
        return [{**t.to_dict(), "file": files.get(t.id), "editable": files.get(t.id) == STUDIO_FILE and t.id in editable,
                 "state": self.state(t)} for t in self._tasks()]

    def get_task(self, task_id: str) -> dict:
        task = self._get(task_id)
        d = self.paths.runs_dir / task.id
        files = self._task_files()
        out: dict = {"task": task.to_dict(), "file": files.get(task.id),
                     "editable": files.get(task.id) == STUDIO_FILE and task.id in self._editable_ids(),
                     "state": self.state(task),
                     "run": None, "error": None, "ideal": "", "warnings": []}
        if (d / "model.json").exists():
            rec = read_json(d / "model.json")
            out["run"] = summarise_run(rec)
            out["warnings"] += self_id_warnings(task.id, "model response", normalise_response(rec.get("final_text") or ""))
        out["variants"] = []
        for f in sorted(d.glob("variant-*.json")) if d.is_dir() else []:
            rec = read_json(f)
            out["variants"].append({"name": rec.get("variant") or f.stem[len("variant-"):], "run": summarise_run(rec),
                                    "rules": rec.get("rules") or "", "mismatch": run_mismatch(task, rec)})
        if (d / "error.json").exists():
            err = read_json(d / "error.json")
            newer = (not (d / "model.json").exists()
                     or (d / "error.json").stat().st_mtime > (d / "model.json").stat().st_mtime)
            out["error"] = {"message": err.get("error"), "at": err.get("at"), "newer": newer}
        if (d / "ideal.md").exists():
            out["ideal"] = (d / "ideal.md").read_text(encoding="utf-8-sig")
            out["warnings"] += self_id_warnings(task.id, "your response", read_ideal(d / "ideal.md"))
        return out

    def suggest_id(self, prompt: str, patient_id: int) -> str:
        existing = {t.id for t in self._tasks()}
        base = f"{slugify(prompt)}-{patient_id}"[:60].strip("-")
        if is_reserved_id(base):
            base = "task-" + base
        cand, n = base, 2
        while cand in existing:
            cand, n = f"{base}-{n}", n + 1
        return cand

    def save_task(self, data: dict) -> dict:
        """Create a task in tasks/studio.yaml, or update one that lives there."""
        if not isinstance(data, dict):
            raise StudioError("expected a JSON object")
        prompt = data.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            raise StudioError("the prompt is empty")
        pid = data.get("patient_id")
        if isinstance(pid, str) and pid.strip().isdigit():
            pid = int(pid)
        if isinstance(pid, bool) or not isinstance(pid, int) or pid < 1:
            raise StudioError("patient_id must be a positive integer")
        if pid not in {p["id"] for p in self.patients(True)}:
            raise StudioError(f"there is no patient {pid} in the dataset")
        effort = data.get("effort") or None
        if effort is not None and effort not in EFFORTS:
            raise StudioError(f"effort must be one of {', '.join(EFFORTS)}")
        model = (data.get("model") or "").strip() or None
        task_id = (data.get("id") or "").strip()
        with self._lock:
            files = self._task_files()
            if not task_id:
                task_id = self.suggest_id(prompt, pid)
            if not ID_RE.match(task_id) or is_reserved_id(task_id):
                raise StudioError("the task id may use only lowercase letters, digits and hyphens, "
                                  "starting with a letter or digit")
            if task_id in files and files[task_id] != STUDIO_FILE:
                raise StudioError(f"task {task_id!r} is defined in {files[task_id]}; edit it there, "
                                  "or pick another id", 409)
            if task_id in files and task_id not in self._editable_ids():
                raise StudioError(f"task {task_id!r} comes from a patient_ids template in {STUDIO_FILE}; "
                                  "edit that entry in the file", 409)
            if data.get("create") and task_id in files:
                raise StudioError(f"a task with id {task_id!r} already exists; pick another id", 409)
            job = self.jobs.get(task_id)
            if job and job["status"] == "running":
                raise StudioError("this task is running; wait for it to finish before editing it", 409)
            path = self.paths.tasks_dir / STUDIO_FILE
            old_text = path.read_text(encoding="utf-8") if path.exists() else None
            entries = (yaml.safe_load(old_text) if old_text else None) or []
            if not isinstance(entries, list):
                raise StudioError(f"{STUDIO_FILE} is not a list of tasks", 409)
            entry: dict = {"id": task_id, "patient_id": pid, "prompt": prompt.strip()}
            if effort:
                entry["effort"] = effort
            if model:
                entry["model"] = model
            for i, e in enumerate(entries):
                if isinstance(e, dict) and e.get("id") == task_id:
                    keep = {k: v for k, v in e.items() if k in ("max_tokens", "mask")}
                    if e.get("patient_id") == pid:  # these point into one patient's chart
                        keep.update({k: v for k, v in e.items() if k in ("encounter_date", "hide")})
                    entries[i] = {**entry, **keep}
                    break
            else:
                entries.append(entry)
            header = "# Written by `pairwise studio`. Hand edits are kept, but comments are not.\n"
            text = header + yaml.safe_dump(entries, sort_keys=False, allow_unicode=True, width=1000)
            self._validate_studio_file(text)
            write_text(path, text)
        return self.get_task(task_id)

    def _validate_studio_file(self, text: str) -> None:
        """Check a candidate studio.yaml alone and against the other task files before it replaces the real one."""
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            cand = Path(tmp) / STUDIO_FILE
            cand.write_text(text, encoding="utf-8")
            try:
                ids = [t.id for _, t in load_task_file(cand)]
            except TaskError as e:
                raise StudioError(str(e))
        others = {tid: f for tid, f in self._task_files().items() if f != STUDIO_FILE}
        clash = [i for i in ids if i in others]
        if clash:
            raise StudioError(f"task id {clash[0]!r} is already used in {others[clash[0]]}", 409)

    def save_ideal(self, task_id: str, text: Any) -> dict:
        task = self._get(task_id)
        if not isinstance(text, str):
            raise StudioError("text must be a string")
        d = self.paths.runs_dir / task.id
        d.mkdir(parents=True, exist_ok=True)
        body = text.replace("\r\n", "\n").replace("\r", "\n")
        write_text(d / "ideal.md", body if body.endswith("\n") or not body else body + "\n")
        return self.get_task(task_id)

    # ---------- runs ----------
    def start_run(self, task_id: str, force: bool = False) -> dict:
        self._get(task_id)  # 404 before anything else
        if not self.has_credentials():
            from .runner import CREDENTIALS_MESSAGE
            raise StudioError(CREDENTIALS_MESSAGE.replace("no Anthropic", "No Anthropic", 1) +
                              " You can also put it in the .env file at the project root.", 409)
        with self._lock:  # read the task under the lock so a concurrent prompt edit can't slip in between
            task = self._get(task_id)
            if (self.paths.runs_dir / task.id / "model.json").exists() and not force:
                raise StudioError("this task already has a run; re-run it to replace it", 409)
            job = self.jobs.get(task.id)
            if job and job["status"] == "running":
                raise StudioError("this task is already running", 409)
            job = {"status": "running", "events": [], "log": [], "error": None,
                   "started_at": _now(), "finished_at": None}
            self.jobs[task.id] = job
        threading.Thread(target=self._run_job, args=(task, job), daemon=True).start()
        return self.job(task.id)

    def _run_job(self, task: Task, job: dict) -> None:
        from . import runner

        try:
            summary = runner.run_tasks([task], runs_dir=self.paths.runs_dir, ehr=self.ehr_factory(),
                                       client=self.client_factory(), db_path=self.paths.sim_db, force=True,
                                       log=job["log"].append, on_progress=job["events"].append)
            if summary["failed"]:
                err = read_json(self.paths.runs_dir / task.id / "error.json")
                job.update(status="failed", error=err.get("error") or "the run failed")
            else:
                job["status"] = "done"
        except (EHRUnavailable, runner.MissingCredentials) as e:
            job.update(status="failed", error=str(e))
        except Exception as e:  # keep the server alive and tell the page what happened
            job.update(status="failed", error=f"{type(e).__name__}: {e}")
        job["finished_at"] = _now()

    def job(self, task_id: str) -> dict:
        job = self.jobs.get(task_id)
        if not job:
            return {"status": "idle", "events": [], "error": None}
        return {k: (list(v) if isinstance(v, list) else v) for k, v in job.items()}

    # ---------- build ----------
    def build(self) -> dict:
        from .build import build_site

        with self._chart_lock:  # shares the chart cache (and key.json) with chart() and other builds
            result = build_site(self.paths, self._tasks(), self.ehr_factory())
        return {"built": result.built, "skipped": [{"id": i, "reason": r} for i, r in result.skipped],
                "warnings": result.warnings, "page": str(result.out_path) if result.out_path else None}


def summarise_run(rec: dict) -> dict:
    calls = []
    for turn in rec.get("turns") or []:
        for c in turn.get("tool_calls") or []:
            calls.append({"name": c.get("name"), "input": c.get("input"), "is_error": c.get("is_error"),
                          "ms": c.get("ms")})
    return {"final_text": rec.get("final_text") or "", "settings": rec.get("settings"), "usage": rec.get("usage"),
            "tool_calls": calls, "served_by": rec.get("served_by") or [], "fallback_used": rec.get("fallback_used"),
            "truncated": rec.get("truncated"), "budget_exhausted": rec.get("budget_exhausted"),
            "started_at": rec.get("started_at"), "finished_at": rec.get("finished_at")}


# ---------- HTTP ----------
ROUTES: list[tuple[str, re.Pattern, str]] = [
    ("GET", re.compile(r"^/$"), "page"),
    ("GET", re.compile(r"^/preview$"), "preview"),
    ("GET", re.compile(r"^/api/patients$"), "patients"),
    ("GET", re.compile(r"^/api/patients/(\d+)/chart$"), "chart"),
    ("GET", re.compile(r"^/api/tasks$"), "tasks"),
    ("POST", re.compile(r"^/api/tasks$"), "save_task"),
    ("GET", re.compile(r"^/api/suggest-id$"), "suggest_id"),
    ("GET", re.compile(r"^/api/tasks/([^/]+)$"), "task"),
    ("PUT", re.compile(r"^/api/tasks/([^/]+)/ideal$"), "ideal"),
    ("POST", re.compile(r"^/api/tasks/([^/]+)/run$"), "run"),
    ("GET", re.compile(r"^/api/tasks/([^/]+)/job$"), "job"),
    ("POST", re.compile(r"^/api/build$"), "build"),
]
CSRF_HEADER = "X-Pairwise-Studio"


def make_server(studio: Studio, host: str = "127.0.0.1", port: int = 8765,
                page_path: Path = PAGE_PATH) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        server_version = "PairwiseStudio"

        def log_message(self, fmt, *args):  # keep the terminal quiet; errors are shown in the page
            pass

        def _allowed_hosts(self) -> set[str]:
            p = self.server.server_address[1]
            return {f"127.0.0.1:{p}", f"localhost:{p}"}

        def _send(self, status: int, body: bytes, ctype: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, obj: Any) -> None:
            self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _read_raw(self) -> None:
            # Always consume the request body, even when the request will be refused: on Windows,
            # closing a socket with unread data resets the connection instead of delivering the reply.
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            self._too_large = n > MAX_BODY
            self._raw = b"" if self._too_large or n <= 0 else self.rfile.read(n)
            if self._too_large:
                self.close_connection = True

        def _body(self) -> Any:
            if self._too_large:
                raise StudioError("request too large", 413)
            try:
                return json.loads(self._raw or b"{}")
            except ValueError:
                raise StudioError("the request body is not valid JSON")

        def _dispatch(self, method: str) -> None:
            self._read_raw()
            # Only this machine's own page may talk to the studio: the Host check stops DNS rebinding,
            # and the custom header (which forces a CORS preflight we never answer) stops other
            # websites from making the browser start paid runs or write files.
            if self.headers.get("Host") not in self._allowed_hosts():
                return self._json(403, {"error": "forbidden host"})
            if method != "GET":
                origin = self.headers.get("Origin")
                if self.headers.get(CSRF_HEADER) != "1" or (origin and urlparse(origin).netloc not in self._allowed_hosts()):
                    return self._json(403, {"error": "forbidden"})
            url = urlparse(self.path)
            query = {k: v[-1] for k, v in parse_qs(url.query).items()}
            for m, pattern, name in ROUTES:
                match = pattern.match(url.path) if m == method else None
                if match:
                    try:
                        return self._route(name, [unquote(g) for g in match.groups()], query)
                    except StudioError as e:
                        return self._json(e.status, {"error": str(e)})
                    except (EHRUnavailable, EHRToolError) as e:
                        return self._json(502, {"error": str(e)})
                    except (KeyError, FileNotFoundError) as e:
                        return self._json(404, {"error": str(e).strip("'\"")})
                    except Exception as e:
                        return self._json(500, {"error": f"{type(e).__name__}: {e}"})
            self._json(404, {"error": "not found"})

        def _route(self, name: str, args: list[str], query: dict) -> None:
            reveal = query.get("reveal") == "1"
            if name == "page":
                return self._send(200, page_path.read_bytes(), "text/html; charset=utf-8")
            if name == "preview":
                p = studio.paths.page_path
                if not p.exists():
                    return self._send(404, b"No rating page has been built yet.", "text/plain; charset=utf-8")
                return self._send(200, p.read_bytes(), "text/html; charset=utf-8")
            if name == "patients":
                return self._json(200, studio.patients(reveal))
            if name == "chart":
                return self._json(200, studio.chart(int(args[0]), reveal))
            if name == "tasks":
                return self._json(200, studio.list_tasks())
            if name == "suggest_id":
                pid = query.get("patient_id", "")
                return self._json(200, {"id": studio.suggest_id(query.get("prompt", ""), int(pid) if pid.isdigit() else 0)})
            if name == "save_task":
                return self._json(200, studio.save_task(self._body()))
            if name == "task":
                return self._json(200, studio.get_task(args[0]))
            if name == "ideal":
                return self._json(200, studio.save_ideal(args[0], self._body().get("text")))
            if name == "run":
                return self._json(202, studio.start_run(args[0], force=bool(self._body().get("force"))))
            if name == "job":
                return self._json(200, studio.job(args[0]))
            if name == "build":
                return self._json(200, studio.build())
            raise StudioError("not found", 404)

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def do_PUT(self):
            self._dispatch("PUT")

    return ThreadingHTTPServer((host, port), Handler)
