# Pairwise EHR Rating Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Python CLI that runs Claude agentically against the Synthetic Hospital EHR simulator for owner-defined prompts, pairs each response with an owner-written response, and builds a blinded, EHR-styled rating page (published as a Claude artifact) whose ratings export back to CSV/JSONL.

**Architecture:** `pairwise/` is a small package of focused modules: task loading, masking, the EHR HTTP client, the agent runner, chart fetching, the site build, and export. A thin `cli.py` wires them together. The rating page is one self-contained HTML template; the build inlines a JSON payload into it. Ratings live in the artifact's `db` capability; the blinding key stays in a local `key.json`.

**Tech Stack:** Python 3.13, `anthropic` (1.x), `httpx`, `pyyaml`, `pytest`; plain HTML/CSS/JS for the page (no build tools).

**Spec:** `docs/superpowers/specs/2026-12-04-pairwise-ehr-rating-design.md`

**Environment facts (verified 2026-12-04):**
- Windows 11, Git Bash. The venv Python is `.venv/Scripts/python`. Run every command from `D:/projects/pairwise`.
- The simulator runs at `http://localhost:8000` (`docker compose up -d` in `synthetic_hospital/`). `POST /auth/token` with `{username, password}` gives `{access_token}`, and an unknown user gets 401. `POST /auth/register` takes `{username, password, role, display_name, department}` and returns 201, or 409 if the user exists. `POST /agent/tools` takes `{tool_name, arguments}` with a Bearer token and returns `{result, ...}`. `GET /agent/tools` returns `[{name, description, parameters}]`, with no auth needed.
- Patient and encounter IDs are integers in the simulator. `tests/fixtures/sim_patient_1679.json` holds real responses for patient 1679. Its keys are `tool_definitions`, `open_chart`, `view_encounters`, `view_problem_list`, `view_medications`, `view_results` (with `labs`, `imaging` and `pathology`), `search_chart_oxycodone`, and `view_encounter_detail` (keyed by the encounter ID as a string). One of the encounter details includes an `assessment` section.
- Patient 1679's `profile.chronic_conditions` = `["Chronic lower back pain", "Otosclerosis", "Thyroid nodule with suspicious sonographic features"]`.

**Parallel execution map (for subagent-driven development):**
- Wave 0: Task 1 (scaffold)
- Wave 1 (parallel): Task 2 (tasks), Task 3 (masking), Task 4 (EHR client), Task 8 (export), Task 10 (page template)
- Wave 2 (parallel): Task 5 (runner), Task 6 (charts)
- Wave 3: Task 7 (build), then Task 9 (CLI)
- Wave 4: Task 11 (live verification and README)

Implementer subagents write files and run tests; the **controller** makes the commits after review (parallel agents must not run `git commit`).

---

## File structure

```
pyproject.toml                 package metadata, deps, pytest config
pairwise/__init__.py           version string
pairwise/__main__.py           `python -m pairwise`
pairwise/config.py             Paths dataclass, simulator URL
pairwise/io.py                 read_json / write_json (atomic, UTF-8)
pairwise/tasks.py              Task dataclass, YAML loading + template expansion
pairwise/masking.py            strip A&P, replace problem list, chart problems from SQLite
pairwise/ehr.py                EHRClient (auth, tool calls), tool schema conversion
pairwise/runner.py             Claude agent loop, run records, run_tasks
pairwise/charts.py             masked chart fetch + cache
pairwise/build.py              ordering, versioning, payload, key.json, page render
pairwise/export.py             ratings + key -> results.csv / results.jsonl
pairwise/cli.py                argparse: status, run, build, export
pairwise/page/template.html    the rating page (CSS + JS inline, payload placeholder)
tests/conftest.py              fixture loader, FakeEHR, fake Anthropic client
tests/fixtures/sim_patient_1679.json   (already exists)
tests/test_*.py                one file per module
README.md                      how to use the pipeline
```

---

### Task 1: Scaffold the package

**Files:**
- Create: `pyproject.toml`, `pairwise/__init__.py`, `pairwise/__main__.py`, `pairwise/config.py`, `pairwise/io.py`, `tests/__init__.py` (empty, so tests can import `tests.conftest`), `tests/conftest.py`, `tests/test_io.py`

- [ ] **Step 1: Write `pyproject.toml`**

```toml
[build-system]
requires = ["setuptools>=69"]
build-backend = "setuptools.build_meta"

[project]
name = "pairwise"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = ["anthropic>=1.0", "httpx>=0.27", "pyyaml>=6"]

[project.optional-dependencies]
dev = ["pytest>=8"]

[project.scripts]
pairwise = "pairwise.cli:main"

[tool.setuptools.packages.find]
include = ["pairwise*"]

[tool.setuptools.package-data]
pairwise = ["page/*.html"]

[tool.pytest.ini_options]
testpaths = ["tests"]
markers = ["live: needs the running simulator (set PAIRWISE_LIVE=1)"]
```

- [ ] **Step 2: Write the package files**

`pairwise/__init__.py`:
```python
"""Pairwise comparison tasks over the Synthetic Hospital EHR."""

__version__ = "0.1.0"
```

`pairwise/__main__.py`:
```python
from .cli import main

raise SystemExit(main())
```

`pairwise/config.py`:
```python
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_SIM_URL = "http://localhost:8000"


@dataclass(frozen=True)
class Paths:
    root: Path

    @property
    def tasks_dir(self) -> Path:
        return self.root / "tasks"

    @property
    def runs_dir(self) -> Path:
        return self.root / "runs"

    @property
    def charts_dir(self) -> Path:
        return self.runs_dir / "_charts"

    @property
    def site_dir(self) -> Path:
        return self.root / "site"

    @property
    def page_path(self) -> Path:
        return self.site_dir / "index.html"

    @property
    def key_path(self) -> Path:
        return self.root / "key.json"

    @property
    def sim_db(self) -> Path:
        return self.root / "synthetic_hospital" / "benchmark_v1.3.db"

    @property
    def ratings_path(self) -> Path:
        return self.runs_dir / "_ratings.json"

    @property
    def names_path(self) -> Path:
        return self.runs_dir / "_raters.json"


def default_paths() -> Paths:
    root = os.environ.get("PAIRWISE_ROOT")
    return Paths(Path(root) if root else Path(__file__).resolve().parent.parent)


def sim_url() -> str:
    return os.environ.get("PAIRWISE_SIM_URL", DEFAULT_SIM_URL)
```

`pairwise/io.py`:
```python
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def read_json(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path: Path, obj: Any) -> None:
    """Write JSON atomically: a temp file in the same folder, then replace."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    os.replace(tmp, path)
```

- [ ] **Step 3: Write `tests/conftest.py` (shared test helpers)**

```python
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
```

- [ ] **Step 4: Write the failing test `tests/test_io.py`**

```python
from pairwise.config import Paths, default_paths
from pairwise.io import read_json, write_json


def test_write_then_read_round_trips_unicode(tmp_path):
    p = tmp_path / "a" / "b.json"
    write_json(p, {"x": "38.1°C", "n": [1, 2]})
    assert read_json(p) == {"x": "38.1°C", "n": [1, 2]}
    assert not (tmp_path / "a" / "b.json.tmp").exists()


def test_paths_layout(tmp_path):
    p = Paths(tmp_path)
    assert p.charts_dir == tmp_path / "runs" / "_charts"
    assert p.sim_db == tmp_path / "synthetic_hospital" / "benchmark_v1.3.db"


def test_default_paths_honours_env(monkeypatch, tmp_path):
    monkeypatch.setenv("PAIRWISE_ROOT", str(tmp_path))
    assert default_paths().root == tmp_path
```

- [ ] **Step 5: Create the venv, install, run the tests**

Run:
```bash
python -m venv .venv && .venv/Scripts/python -m pip install -q -e ".[dev]" && .venv/Scripts/python -c "import anthropic, httpx, yaml; print(anthropic.__version__)" && .venv/Scripts/python -m pytest tests/test_io.py -q
```
Expected: prints an anthropic version starting with `1.`, then `3 passed`. If pip cannot find `anthropic>=1.0`, change the pin to the newest available version, note it in the report, and continue.

- [ ] **Step 6: Commit (controller)**

```bash
git add pyproject.toml pairwise tests && git commit -m "feat: scaffold pairwise package"
```

---

### Task 2: Task definitions (`pairwise/tasks.py`)

**Files:**
- Create: `pairwise/tasks.py`, `tests/test_tasks.py`

- [ ] **Step 1: Write the failing tests**

```python
import pytest

from pairwise.tasks import Task, TaskError, load_tasks


def write(tmp_path, name, text):
    d = tmp_path / "tasks"
    d.mkdir(exist_ok=True)
    (d / name).write_text(text, encoding="utf-8")
    return d


def test_single_task(tmp_path):
    d = write(tmp_path, "a.yaml", """
- id: ruq-pain-1679
  patient_id: 1679
  prompt: "  What matters for the RUQ workup?  "
""")
    assert load_tasks(d) == [Task(id="ruq-pain-1679", patient_id=1679, prompt="What matters for the RUQ workup?")]


def test_template_expands_per_patient(tmp_path):
    d = write(tmp_path, "a.yaml", """
- id: previsit
  patient_ids: [1679, 1680]
  prompt: "Summarise patient {patient_id}."
  effort: medium
  mask: false
""")
    tasks = load_tasks(d)
    assert [t.id for t in tasks] == ["previsit-1679", "previsit-1680"]
    assert tasks[1].prompt == "Summarise patient 1680."
    assert tasks[0].effort == "medium" and tasks[0].mask is False


def test_files_load_in_name_order(tmp_path):
    write(tmp_path, "b.yaml", "- {id: b-1, patient_id: 2, prompt: x}\n")
    d = write(tmp_path, "a.yml", "- {id: a-1, patient_id: 1, prompt: x}\n")
    assert [t.id for t in load_tasks(d)] == ["a-1", "b-1"]


def test_missing_dir_gives_no_tasks(tmp_path):
    assert load_tasks(tmp_path / "nope") == []


@pytest.mark.parametrize("text, message", [
    ("- {id: Bad_ID, patient_id: 1, prompt: x}\n", "must match"),
    ("- {id: a, prompt: x}\n", "exactly one of patient_id or patient_ids"),
    ("- {id: a, patient_id: 1, patient_ids: [2], prompt: x}\n", "exactly one of patient_id or patient_ids"),
    ("- {id: a, patient_id: '1', prompt: x}\n", "positive integer"),
    ("- {id: a, patient_id: 1, prompt: ''}\n", "non-empty string"),
    ("- {id: a, patient_id: 1, prompt: x, effort: extreme}\n", "effort must be one of"),
    ("- {id: a, patient_id: 1, prompt: x, colour: red}\n", "unknown field(s): colour"),
    ("{id: a}\n", "top level must be a list"),
])
def test_invalid_entries_name_file_and_entry(tmp_path, text, message):
    d = write(tmp_path, "bad.yaml", text)
    with pytest.raises(TaskError) as e:
        load_tasks(d)
    assert "bad.yaml" in str(e.value)
    assert message in str(e.value)


def test_duplicate_ids_across_files(tmp_path):
    write(tmp_path, "a.yaml", "- {id: dup-1, patient_id: 1, prompt: x}\n")
    d = write(tmp_path, "b.yaml", "- {id: dup, patient_ids: [1], prompt: x}\n")
    with pytest.raises(TaskError, match="duplicate task id 'dup-1'"):
        load_tasks(d)
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/Scripts/python -m pytest tests/test_tasks.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'pairwise.tasks'`

- [ ] **Step 3: Implement `pairwise/tasks.py`**

```python
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from pathlib import Path

import yaml

ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
OPTIONAL_FIELDS = {"model", "max_tokens", "effort", "mask"}
ALLOWED_FIELDS = {"id", "prompt", "patient_id", "patient_ids"} | OPTIONAL_FIELDS


class TaskError(ValueError):
    """A task file breaks a rule; the message names the file and the entry."""


@dataclass(frozen=True)
class Task:
    id: str
    patient_id: int
    prompt: str
    model: str | None = None
    max_tokens: int | None = None
    effort: str | None = None
    mask: bool = True

    def to_dict(self) -> dict:
        return asdict(self)


def _err(file: Path, i: int, msg: str) -> TaskError:
    return TaskError(f"{file.name} entry {i + 1}: {msg}")


def _patient_id(value, file: Path, i: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise _err(file, i, f"patient id must be a positive integer, got {value!r}")
    return value


def _optional(entry: dict, file: Path, i: int) -> dict:
    out: dict = {}
    if "model" in entry:
        if not isinstance(entry["model"], str) or not entry["model"].strip():
            raise _err(file, i, "model must be a non-empty string")
        out["model"] = entry["model"].strip()
    if "max_tokens" in entry:
        v = entry["max_tokens"]
        if isinstance(v, bool) or not isinstance(v, int) or v < 1:
            raise _err(file, i, "max_tokens must be a positive integer")
        out["max_tokens"] = v
    if "effort" in entry:
        if entry["effort"] not in EFFORTS:
            raise _err(file, i, f"effort must be one of {', '.join(EFFORTS)}")
        out["effort"] = entry["effort"]
    if "mask" in entry:
        if not isinstance(entry["mask"], bool):
            raise _err(file, i, "mask must be true or false")
        out["mask"] = entry["mask"]
    return out


def _expand(entry, file: Path, i: int) -> list[Task]:
    if not isinstance(entry, dict):
        raise _err(file, i, "each task must be a mapping")
    unknown = set(entry) - ALLOWED_FIELDS
    if unknown:
        raise _err(file, i, f"unknown field(s): {', '.join(sorted(unknown))}")
    task_id, prompt = entry.get("id"), entry.get("prompt")
    if not isinstance(task_id, str) or not ID_RE.match(task_id):
        raise _err(file, i, f"id {task_id!r} must match {ID_RE.pattern}")
    if not isinstance(prompt, str) or not prompt.strip():
        raise _err(file, i, "prompt must be a non-empty string")
    if ("patient_id" in entry) == ("patient_ids" in entry):
        raise _err(file, i, "give exactly one of patient_id or patient_ids")
    extra = _optional(entry, file, i)
    if "patient_id" in entry:
        pid = _patient_id(entry["patient_id"], file, i)
        return [Task(id=task_id, patient_id=pid, prompt=prompt.strip(), **extra)]
    pids = entry["patient_ids"]
    if not isinstance(pids, list) or not pids:
        raise _err(file, i, "patient_ids must be a non-empty list")
    return [
        Task(id=f"{task_id}-{pid}", patient_id=pid,
             prompt=prompt.replace("{patient_id}", str(pid)).strip(), **extra)
        for pid in (_patient_id(p, file, i) for p in pids)
    ]


def load_tasks(tasks_dir: Path) -> list[Task]:
    tasks_dir = Path(tasks_dir)
    if not tasks_dir.exists():
        return []
    files = sorted([*tasks_dir.glob("*.yaml"), *tasks_dir.glob("*.yml")], key=lambda p: p.name)
    tasks: list[Task] = []
    seen: dict[str, str] = {}
    for file in files:
        data = yaml.safe_load(file.read_text(encoding="utf-8")) or []
        if not isinstance(data, list):
            raise TaskError(f"{file.name}: top level must be a list of tasks")
        for i, entry in enumerate(data):
            for task in _expand(entry, file, i):
                if task.id in seen:
                    raise TaskError(f"{file.name} entry {i + 1}: duplicate task id {task.id!r} (also in {seen[task.id]})")
                seen[task.id] = file.name
                tasks.append(task)
    return tasks
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/Scripts/python -m pytest tests/test_tasks.py -q`
Expected: `13 passed`

- [ ] **Step 5: Commit (controller)**

```bash
git add pairwise/tasks.py tests/test_tasks.py && git commit -m "feat: task definitions with template expansion"
```

---

### Task 3: Masking (`pairwise/masking.py`)

The rules copy `synthetic_hospital/epic_sim/app/services/env_service.py` (`strip_outcome_sections`, `replace_problem_list`, and the `chart_problems` shape built in `_load_context`).

**Files:**
- Create: `pairwise/masking.py`, `tests/test_masking.py`

- [ ] **Step 1: Write the failing tests**

```python
import json
import sqlite3

import pytest

from pairwise.masking import (chart_problems_from_profile, load_chart_problems, mask,
                              strip_outcome_sections)
from tests.conftest import CHRONIC_1679

PROBLEMS = [{"display_name": n, "source": "chart_history"} for n in CHRONIC_1679]


def test_strip_drops_assessment_and_plan_sections_at_any_depth():
    obs = {"sections": [{"section_type": "hpi", "section_text": "a"},
                        {"section_type": "Assessment", "section_text": "dx"},
                        {"section_type": "plan", "section_text": "rx"}],
           "nested": [[{"section_type": "plan", "section_text": "x"}]]}
    out = strip_outcome_sections(obs)
    assert [s["section_type"] for s in out["sections"]] == ["hpi"]
    assert out["nested"] == [[]]


def test_strip_drops_string_assessment_keys_but_keeps_other_types():
    out = strip_outcome_sections({"assessment": "dx", "plan": {"keep": 1}, "hpi": "a"})
    assert out == {"plan": {"keep": 1}, "hpi": "a"}


def test_mask_replaces_problem_list_tools(sim_fx):
    assert mask("view_problem_list", sim_fx["view_problem_list"], PROBLEMS) == PROBLEMS
    chart = mask("open_chart", sim_fx["open_chart"], PROBLEMS)
    assert chart["active_problems"] == PROBLEMS
    assert chart["name"] == sim_fx["open_chart"]["name"]
    assert "icd10_code" not in json.dumps(chart)


def test_mask_strips_fixture_assessment(sim_fx):
    details = sim_fx["view_encounter_detail"]
    assert any(s["section_type"] == "assessment" for d in details.values() for s in d["sections"])
    for d in details.values():
        out = mask("view_encounter_detail", d, PROBLEMS)
        assert all(s["section_type"] not in ("assessment", "plan") for s in out["sections"])


def test_mask_leaves_other_tools_untouched(sim_fx):
    assert mask("view_medications", sim_fx["view_medications"], PROBLEMS) == sim_fx["view_medications"]


def test_mask_returns_copies_not_the_input(sim_fx):
    original = json.dumps(sim_fx["open_chart"], sort_keys=True)
    mask("open_chart", sim_fx["open_chart"], PROBLEMS)
    assert json.dumps(sim_fx["open_chart"], sort_keys=True) == original


def test_chart_problems_from_profile_handles_strings_dicts_and_blanks():
    profile = {"chronic_conditions": ["Asthma", {"name": "CKD"}, {"condition": "HTN"}, ""]}
    assert chart_problems_from_profile(profile) == [
        {"display_name": "Asthma", "source": "chart_history"},
        {"display_name": "CKD", "source": "chart_history"},
        {"display_name": "HTN", "source": "chart_history"},
    ]


def test_load_chart_problems_reads_sqlite(tmp_path):
    db = tmp_path / "bench.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE longitudinal_patients (patient_id INTEGER, profile TEXT)")
    con.execute("INSERT INTO longitudinal_patients VALUES (1679, ?)",
                (json.dumps({"chronic_conditions": CHRONIC_1679}),))
    con.commit()
    con.close()
    assert load_chart_problems(db, 1679) == PROBLEMS
    with pytest.raises(KeyError):
        load_chart_problems(db, 9999)


def test_load_chart_problems_missing_db(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_chart_problems(tmp_path / "missing.db", 1)
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/Scripts/python -m pytest tests/test_masking.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'pairwise.masking'`

- [ ] **Step 3: Implement `pairwise/masking.py`**

```python
"""Keep the answer out of what the model (and the raters) see.

Same rules as the simulator's /env endpoints (epic_sim/app/services/env_service.py):
assessment and plan sections are removed, and the problem list is replaced by the
patient's documented chronic conditions instead of the graph-derived diagnoses,
which are the benchmark's reference answers.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

OUTCOME_SECTIONS = frozenset({"assessment", "plan"})


def strip_outcome_sections(obj: Any) -> Any:
    """Recursively drop assessment/plan section entries (returns new objects)."""
    if isinstance(obj, list):
        return [strip_outcome_sections(i) for i in obj
                if not (isinstance(i, dict) and str(i.get("section_type", "")).lower() in OUTCOME_SECTIONS)]
    if isinstance(obj, dict):
        return {k: strip_outcome_sections(v) for k, v in obj.items()
                if not (k.lower() in OUTCOME_SECTIONS and isinstance(v, str))}
    return obj


def replace_problem_list(tool: str, obs: Any, chart_problems: list[dict]) -> Any:
    if tool == "view_problem_list":
        return [dict(p) for p in chart_problems]
    if tool == "open_chart" and isinstance(obs, dict) and "active_problems" in obs:
        return {**obs, "active_problems": [dict(p) for p in chart_problems]}
    return obs


def mask(tool: str, obs: Any, chart_problems: list[dict]) -> Any:
    return replace_problem_list(tool, strip_outcome_sections(obs), chart_problems)


def chart_problems_from_profile(profile: dict) -> list[dict]:
    out = []
    for c in profile.get("chronic_conditions") or []:
        name = c if not isinstance(c, dict) else (c.get("name") or c.get("condition") or "")
        if name:
            out.append({"display_name": str(name), "source": "chart_history"})
    return out


def load_chart_problems(db_path: Path, patient_id: int) -> list[dict]:
    db_path = Path(db_path)
    if not db_path.exists():
        raise FileNotFoundError(f"benchmark database not found: {db_path}")
    con = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        row = con.execute(
            "SELECT profile FROM longitudinal_patients WHERE CAST(patient_id AS TEXT) = ?",
            (str(patient_id),),
        ).fetchone()
    finally:
        con.close()
    if row is None:
        raise KeyError(f"patient {patient_id} is not in {db_path.name}")
    profile = json.loads(row[0]) if isinstance(row[0], str) else (row[0] or {})
    return chart_problems_from_profile(profile)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/Scripts/python -m pytest tests/test_masking.py -q`
Expected: `9 passed`

- [ ] **Step 5: Commit (controller)**

```bash
git add pairwise/masking.py tests/test_masking.py && git commit -m "feat: mask assessment/plan and coded problem list"
```

---

### Task 4: EHR client (`pairwise/ehr.py`)

**Files:**
- Create: `pairwise/ehr.py`, `tests/test_ehr.py`

- [ ] **Step 1: Write the failing tests**

```python
import json

import httpx
import pytest

from pairwise.ehr import (READ_ONLY_TOOLS, EHRClient, EHRToolError, EHRUnavailable,
                          to_anthropic_tools)


class SimServer:
    """Minimal fake of the simulator's auth and tool endpoints."""

    def __init__(self, tool_defs, users=None):
        self.tool_defs = tool_defs
        self.users = dict(users or {})
        self.log = []
        self.expire_next = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content or b"{}")
        self.log.append((request.method, path))
        if path == "/auth/token":
            if self.users.get(body["username"]) != body["password"]:
                return httpx.Response(401, json={"detail": "Invalid username or password"})
            return httpx.Response(200, json={"access_token": "tok", "token_type": "bearer"})
        if path == "/auth/register":
            if body["username"] in self.users:
                return httpx.Response(409, json={"detail": "exists"})
            assert body["role"] == "attending"
            self.users[body["username"]] = body["password"]
            return httpx.Response(201, json={})
        if path == "/agent/tools" and request.method == "GET":
            return httpx.Response(200, json=self.tool_defs)
        if path == "/agent/tools":
            if self.expire_next:
                self.expire_next = False
                return httpx.Response(401, json={"detail": "expired"})
            assert request.headers["Authorization"] == "Bearer tok"
            if body["tool_name"] == "boom":
                return httpx.Response(500, text="Internal Server Error")
            return httpx.Response(200, json={"result": {"tool": body["tool_name"], "args": body["arguments"]}})
        return httpx.Response(404)


def client_for(server):
    return EHRClient("http://sim", http=httpx.Client(transport=httpx.MockTransport(server)))


def test_registers_on_first_login_then_calls(sim_fx):
    server = SimServer(sim_fx["tool_definitions"])
    ehr = client_for(server)
    assert ehr.call("open_chart", {"patient_id": 1}) == {"tool": "open_chart", "args": {"patient_id": 1}}
    assert ("POST", "/auth/register") in server.log


def test_existing_user_skips_register(sim_fx):
    server = SimServer(sim_fx["tool_definitions"], users={"pairwise_attending": "pairwise-local-only-password"})
    client_for(server).call("open_chart", {"patient_id": 1})
    assert ("POST", "/auth/register") not in server.log


def test_relogin_once_on_401(sim_fx):
    server = SimServer(sim_fx["tool_definitions"])
    ehr = client_for(server)
    ehr.call("open_chart", {"patient_id": 1})
    server.expire_next = True
    assert ehr.call("view_encounters", {"patient_id": 1})["tool"] == "view_encounters"


def test_write_tools_are_refused_without_a_request(sim_fx):
    server = SimServer(sim_fx["tool_definitions"])
    with pytest.raises(EHRToolError, match="not available"):
        client_for(server).call("submit_diagnosis", {})
    assert server.log == []


def test_server_error_becomes_tool_error(sim_fx, monkeypatch):
    server = SimServer(sim_fx["tool_definitions"])
    monkeypatch.setattr("pairwise.ehr.READ_ONLY_TOOLS", (*READ_ONLY_TOOLS, "boom"))
    with pytest.raises(EHRToolError, match="HTTP 500"):
        client_for(server).call("boom", {})


def test_unreachable_simulator():
    def down(request):
        raise httpx.ConnectError("refused")
    ehr = EHRClient("http://sim", http=httpx.Client(transport=httpx.MockTransport(down)))
    with pytest.raises(EHRUnavailable, match="docker compose up -d"):
        ehr.call("open_chart", {"patient_id": 1})


def test_tool_definitions_are_read_only_and_ordered(sim_fx):
    defs = client_for(SimServer(sim_fx["tool_definitions"])).tool_definitions()
    assert [d["name"] for d in defs] == list(READ_ONLY_TOOLS)


def test_to_anthropic_tools(sim_fx):
    tools = to_anthropic_tools(sim_fx["tool_definitions"][:1])
    assert set(tools[0]) == {"name", "description", "input_schema"}
    assert tools[0]["input_schema"]["type"] == "object"
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/Scripts/python -m pytest tests/test_ehr.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'pairwise.ehr'`

- [ ] **Step 3: Implement `pairwise/ehr.py`**

```python
from __future__ import annotations

from typing import Any

import httpx

READ_ONLY_TOOLS: tuple[str, ...] = (
    "search_patients", "open_chart", "view_encounters", "view_encounter_detail",
    "view_section", "view_results", "view_medications", "view_problem_list", "search_chart",
)


class EHRUnavailable(RuntimeError):
    """The simulator cannot be reached at all."""


class EHRToolError(RuntimeError):
    """A tool call (or auth) failed; the message is safe to show the model."""


class EHRClient:
    def __init__(self, base_url: str, *, username: str = "pairwise_attending",
                 password: str = "pairwise-local-only-password", http: httpx.Client | None = None):
        self.base_url = base_url.rstrip("/")
        self._http = http or httpx.Client(timeout=60.0)
        self._username = username
        self._password = password
        self._token: str | None = None

    def _request(self, method: str, path: str, **kw) -> httpx.Response:
        try:
            return self._http.request(method, self.base_url + path, **kw)
        except httpx.TransportError as e:
            raise EHRUnavailable(
                f"Cannot reach the EHR simulator at {self.base_url} ({type(e).__name__}). "
                "Start it with `docker compose up -d` in synthetic_hospital/."
            ) from e

    def _token_request(self) -> httpx.Response:
        return self._request("POST", "/auth/token", json={"username": self._username, "password": self._password})

    def login(self) -> None:
        r = self._token_request()
        if r.status_code == 401:
            reg = self._request("POST", "/auth/register", json={
                "username": self._username, "password": self._password, "role": "attending",
                "display_name": "Pairwise Agent", "department": "Internal Medicine",
            })
            if reg.status_code not in (201, 409):
                raise EHRToolError(f"register failed: HTTP {reg.status_code} {reg.text[:200]}")
            r = self._token_request()
        if r.status_code != 200:
            raise EHRToolError(f"login failed: HTTP {r.status_code} {r.text[:200]}")
        self._token = r.json()["access_token"]

    def tool_definitions(self) -> list[dict]:
        r = self._request("GET", "/agent/tools")
        if r.status_code != 200:
            raise EHRToolError(f"listing tools failed: HTTP {r.status_code}")
        by_name = {t["name"]: t for t in r.json()}
        missing = [n for n in READ_ONLY_TOOLS if n not in by_name]
        if missing:
            raise EHRToolError(f"simulator is missing tools: {', '.join(missing)}")
        return [by_name[n] for n in READ_ONLY_TOOLS]

    def call(self, name: str, arguments: dict) -> Any:
        if name not in READ_ONLY_TOOLS:
            raise EHRToolError(f"Tool {name!r} is not available.")
        if self._token is None:
            self.login()
        payload = {"tool_name": name, "arguments": arguments}
        r = self._request("POST", "/agent/tools", json=payload, headers={"Authorization": f"Bearer {self._token}"})
        if r.status_code == 401:
            self.login()
            r = self._request("POST", "/agent/tools", json=payload, headers={"Authorization": f"Bearer {self._token}"})
        if r.status_code != 200:
            try:
                detail = r.json().get("detail", r.text)
            except ValueError:
                detail = r.text
            raise EHRToolError(f"HTTP {r.status_code}: {str(detail)[:500]}")
        return r.json().get("result")


def to_anthropic_tools(defs: list[dict]) -> list[dict]:
    return [{"name": d["name"], "description": d["description"], "input_schema": d["parameters"]} for d in defs]
```

Note: `test_server_error_becomes_tool_error` patches `pairwise.ehr.READ_ONLY_TOOLS`. `call` reads the module global at call time, so the patch takes effect.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/Scripts/python -m pytest tests/test_ehr.py -q`
Expected: `8 passed`

- [ ] **Step 5: Commit (controller)**

```bash
git add pairwise/ehr.py tests/test_ehr.py && git commit -m "feat: EHR simulator client with read-only tools"
```

---

### Task 5: Agent runner (`pairwise/runner.py`)

API facts for `claude-opus-5-5` (from the claude-api skill):
- Thinking can't be disabled, so omit `thinking` (adaptive is the default).
- Set the effort explicitly via `output_config={"effort": ...}`; this model defaults to `medium`.
- Forced `tool_choice` `any`/`tool` returns a 400; `{"type": "none"}` is fine.
- Append `response.content` back unchanged, because thinking blocks must be preserved.
- Refusal fallback: `client.beta.messages.create(..., betas=["server-side-fallback-2026-07-01"], fallbacks="default")`. When a fallback model answered, `response.usage.iterations` contains an entry whose `type` is `"fallback_message"`.

**Files:**
- Create: `pairwise/runner.py`, `tests/test_runner.py`

- [ ] **Step 1: Write the failing tests**

```python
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
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/Scripts/python -m pytest tests/test_runner.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'pairwise.runner'`

- [ ] **Step 3: Implement `pairwise/runner.py`**

```python
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import anthropic

from .ehr import EHRToolError, EHRUnavailable, to_anthropic_tools
from .io import write_json
from .masking import load_chart_problems, mask
from .tasks import Task

DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_MAX_TOKENS = 16000
DEFAULT_EFFORT = "high"
TOOL_BUDGET = 40
MAX_OBS_CHARS = 8000
FALLBACK_BETA = "server-side-fallback-2026-07-01"
USAGE_FIELDS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")

SYSTEM_PROMPT = """You are a clinical assistant working inside a hospital electronic health record (EHR). A clinician has a question about one patient. Use the EHR tools to look up what you need in that patient's chart, then answer.

- Base your answer on what the chart documents. If something the question depends on is not in the chart, say so rather than assuming it.
- When you rely on a finding, say where it came from, such as the encounter date or the kind of note.
- Write for a busy clinician: lead with what matters most, and keep the answer as short as the question allows.
- Your final message is shown to the clinician as your answer, so don't describe the tools or how you searched."""

BUDGET_MESSAGE = "You have used all available chart lookups. Answer the question now with what you have found."


class RunFailed(RuntimeError):
    def __init__(self, message: str, record: dict | None = None):
        super().__init__(message)
        self.record = record


@dataclass(frozen=True)
class RunSettings:
    model: str = DEFAULT_MODEL
    max_tokens: int = DEFAULT_MAX_TOKENS
    effort: str = DEFAULT_EFFORT
    fallbacks: bool = True
    tool_budget: int = TOOL_BUDGET


def resolve_settings(task: Task, overrides: dict | None = None) -> RunSettings:
    """Precedence: command-line override, then the task file, then the defaults."""
    o = {k: v for k, v in (overrides or {}).items() if v is not None}
    return RunSettings(
        model=o.get("model") or task.model or DEFAULT_MODEL,
        max_tokens=o.get("max_tokens") or task.max_tokens or DEFAULT_MAX_TOKENS,
        effort=o.get("effort") or task.effort or DEFAULT_EFFORT,
        fallbacks=o.get("fallbacks", True),
        tool_budget=o.get("tool_budget", TOOL_BUDGET),
    )


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _dump(block: Any) -> dict:
    if hasattr(block, "model_dump"):
        return block.model_dump(mode="json", exclude_none=True)
    if isinstance(block, dict):
        return dict(block)
    return {k: v for k, v in vars(block).items() if v is not None}


def render_result(result: Any) -> str:
    text = result if isinstance(result, str) else json.dumps(result, indent=1, ensure_ascii=False, default=str)
    if len(text) > MAX_OBS_CHARS:
        text = text[:MAX_OBS_CHARS] + "\n[OUTPUT TRUNCATED]"
    return text


def execute_tool(ehr, name: str, args: dict, chart_problems: list[dict], mask_enabled: bool) -> tuple[Any, bool]:
    try:
        raw = ehr.call(name, args)
    except EHRToolError as e:
        return {"error": str(e)}, True
    out = mask(name, raw, chart_problems) if mask_enabled else raw
    return out, isinstance(out, dict) and set(out) == {"error"}


def _create(client, settings: RunSettings, messages: list, tools: list, final: bool):
    kw: dict = dict(model=settings.model, max_tokens=settings.max_tokens, system=SYSTEM_PROMPT,
                    messages=messages, tools=tools, output_config={"effort": settings.effort})
    if final:
        kw["tool_choice"] = {"type": "none"}
    if settings.fallbacks:
        return client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default", **kw)
    return client.messages.create(**kw)


def _fallback_ran(resp) -> bool:
    iterations = getattr(resp.usage, "iterations", None) or []
    return any(getattr(e, "type", None) == "fallback_message" for e in iterations)


def run_task(task: Task, *, ehr, client, chart_problems: list[dict], settings: RunSettings) -> dict:
    tools = to_anthropic_tools(ehr.tool_definitions())
    messages: list[dict] = [{"role": "user", "content": f"Patient ID: {task.patient_id}\n\n{task.prompt}"}]
    record: dict = {"schema": 1, "task": task.to_dict(), "settings": asdict(settings), "started_at": _now(),
                    "turns": [], "usage": {f: 0 for f in USAGE_FIELDS}}
    calls_used, final, fallback_used, served_by = 0, False, False, set()
    while True:
        resp = _create(client, settings, messages, tools, final)
        for f in USAGE_FIELDS:
            record["usage"][f] += getattr(resp.usage, f, 0) or 0
        served_by.add(resp.model)
        fallback_used = fallback_used or _fallback_ran(resp)
        turn = {"stop_reason": resp.stop_reason, "content": [_dump(b) for b in resp.content], "tool_calls": []}
        record["turns"].append(turn)
        messages.append({"role": "assistant", "content": resp.content})
        if resp.stop_reason == "pause_turn":
            continue
        if resp.stop_reason != "tool_use" or final:
            break
        results: list[dict] = []
        for b in resp.content:
            if getattr(b, "type", None) != "tool_use":
                continue
            calls_used += 1
            args = dict(b.input or {})
            t0 = time.perf_counter()
            if calls_used > settings.tool_budget:
                out, is_error = {"error": "Tool budget exhausted."}, True
            else:
                out, is_error = execute_tool(ehr, b.name, args, chart_problems, task.mask)
            turn["tool_calls"].append({"id": b.id, "name": b.name, "input": args, "result": out,
                                       "is_error": is_error, "ms": round((time.perf_counter() - t0) * 1000)})
            result = {"type": "tool_result", "tool_use_id": b.id, "content": render_result(out)}
            if is_error:
                result["is_error"] = True
            results.append(result)
        if calls_used >= settings.tool_budget:
            final = True
            results.append({"type": "text", "text": BUDGET_MESSAGE})
        messages.append({"role": "user", "content": results})
    last = record["turns"][-1]
    text = "\n\n".join(b.get("text", "") for b in last["content"] if b.get("type") == "text").strip()
    record.update(final_text=text, stop_reason=last["stop_reason"], tool_calls_used=calls_used,
                  budget_exhausted=final, truncated=last["stop_reason"] == "max_tokens",
                  served_by=sorted(served_by), fallback_used=fallback_used, finished_at=_now())
    if last["stop_reason"] == "refusal":
        raise RunFailed("the model refused the request", record)
    if not text:
        raise RunFailed(f"the model returned no answer text (stop_reason={last['stop_reason']})", record)
    return record


def run_tasks(tasks: list[Task], *, runs_dir: Path, ehr, client, db_path: Path, overrides: dict | None = None,
              force: bool = False, log: Callable[[str], None] = print) -> dict:
    summary: dict[str, list[str]] = {"ran": [], "skipped": [], "failed": []}
    for task in tasks:
        task_dir = Path(runs_dir) / task.id
        out = task_dir / "model.json"
        if out.exists() and not force:
            summary["skipped"].append(task.id)
            log(f"skip    {task.id} (already run; use --force to redo)")
            continue
        settings = resolve_settings(task, overrides)
        log(f"run     {task.id} ({settings.model}, effort {settings.effort})")
        try:
            chart_problems = load_chart_problems(db_path, task.patient_id)
            record = run_task(task, ehr=ehr, client=client, chart_problems=chart_problems, settings=settings)
        except EHRUnavailable:
            raise
        except (RunFailed, EHRToolError, KeyError, FileNotFoundError, anthropic.APIError) as e:
            write_json(task_dir / "error.json", {"task_id": task.id, "error": f"{type(e).__name__}: {e}",
                                                 "at": _now(), "record": getattr(e, "record", None)})
            summary["failed"].append(task.id)
            log(f"FAILED  {task.id}: {type(e).__name__}: {e}")
            continue
        write_json(out, record)
        (task_dir / "error.json").unlink(missing_ok=True)
        summary["ran"].append(task.id)
        notes = [n for n, on in (("fallback model answered", record["fallback_used"]),
                                 ("answer truncated", record["truncated"]),
                                 ("tool budget hit", record["budget_exhausted"])) if on]
        log(f"ok      {task.id}: {record['tool_calls_used']} tool calls" + (f" [{'; '.join(notes)}]" if notes else ""))
    return summary
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/Scripts/python -m pytest tests/test_runner.py -q`
Expected: `9 passed`

- [ ] **Step 5: Commit (controller)**

```bash
git add pairwise/runner.py tests/test_runner.py && git commit -m "feat: agentic Claude runner over the masked EHR"
```

---

### Task 6: Chart fetch (`pairwise/charts.py`)

**Files:**
- Create: `pairwise/charts.py`, `tests/test_charts.py`

- [ ] **Step 1: Write the failing tests**

```python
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
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/Scripts/python -m pytest tests/test_charts.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'pairwise.charts'`

- [ ] **Step 3: Implement `pairwise/charts.py`**

```python
"""Fetch a patient's chart through the same masked tools the model used."""
from __future__ import annotations

from pathlib import Path

from .io import read_json, write_json
from .masking import load_chart_problems, mask

RESULT_TYPES = ("labs", "imaging", "pathology")
DEMOGRAPHIC_FIELDS = ("name", "age", "sex", "race_ethnicity", "insurance", "pcp")


def chart_key(patient_id: int, mask_enabled: bool) -> str:
    return str(patient_id) if mask_enabled else f"{patient_id}-unmasked"


def _newest_first(items: list[dict]) -> list[dict]:
    return sorted(items, key=lambda x: (str(x.get("date") or ""), x.get("encounter_id") or 0), reverse=True)


def fetch_chart(ehr, patient_id: int, chart_problems: list[dict], *, mask_enabled: bool = True) -> dict:
    def get(tool: str, **args):
        raw = ehr.call(tool, args)
        return mask(tool, raw, chart_problems) if mask_enabled else raw

    summary = get("open_chart", patient_id=patient_id) or {}
    encounters = []
    for e in get("view_encounters", patient_id=patient_id) or []:
        d = get("view_encounter_detail", encounter_id=e["encounter_id"])
        if not isinstance(d, dict) or "sections" not in d:
            continue
        sections = sorted(d["sections"], key=lambda s: s.get("section_order") or 0)
        encounters.append({
            "encounter_id": d.get("encounter_id"), "date": d.get("date"), "type": d.get("type"),
            "department": d.get("department"), "attending": d.get("attending"),
            "chief_complaint": d.get("chief_complaint"),
            "sections": [{"section_type": s.get("section_type"), "section_text": s.get("section_text") or ""}
                         for s in sections],
        })
    encounters = _newest_first(encounters)
    dates = {e["encounter_id"]: e["date"] for e in encounters}
    medications = _newest_first([
        {"encounter_id": s.get("encounter_id"), "date": dates.get(s.get("encounter_id")), "text": s.get("section_text") or ""}
        for s in get("view_medications", patient_id=patient_id) or []
    ])
    results = {
        rt: _newest_first([
            {"encounter_id": r.get("encounter_id"), "date": r.get("encounter_date"), "text": r.get("section_text") or ""}
            for r in get("view_results", patient_id=patient_id, result_type=rt) or []
        ])
        for rt in RESULT_TYPES
    }
    return {
        "patient_id": patient_id,
        "masked": mask_enabled,
        "demographics": {k: summary.get(k) for k in DEMOGRAPHIC_FIELDS},
        "allergies": summary.get("allergies") or [],
        "problems": get("view_problem_list", patient_id=patient_id) or [],
        "encounters": encounters,
        "medications": medications,
        "results": results,
    }


def load_or_fetch_chart(charts_dir: Path, ehr, db_path: Path, patient_id: int, mask_enabled: bool,
                        refresh: bool = False) -> tuple[str, dict]:
    key = chart_key(patient_id, mask_enabled)
    path = Path(charts_dir) / f"{key}.json"
    if path.exists() and not refresh:
        return key, read_json(path)
    chart = fetch_chart(ehr, patient_id, load_chart_problems(db_path, patient_id), mask_enabled=mask_enabled)
    write_json(path, chart)
    return key, chart
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/Scripts/python -m pytest tests/test_charts.py -q`
Expected: `4 passed`

- [ ] **Step 5: Commit (controller)**

```bash
git add pairwise/charts.py tests/test_charts.py && git commit -m "feat: masked chart fetch with cache"
```

---

### Task 7: Site build (`pairwise/build.py`)

Depends on Task 6 (charts) and Task 10 (`pairwise/page/template.html` must exist and contain `__PAIRWISE_PAYLOAD__` exactly once).

**Files:**
- Create: `pairwise/build.py`, `tests/test_build.py`

- [ ] **Step 1: Write the failing tests**

```python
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
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/Scripts/python -m pytest tests/test_build.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'pairwise.build'`

- [ ] **Step 3: Implement `pairwise/build.py`**

```python
from __future__ import annotations

import hashlib
import json
import random
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .charts import chart_key, load_or_fetch_chart
from .config import Paths
from .io import read_json, write_json
from .tasks import Task

PLACEHOLDER = "__PAIRWISE_PAYLOAD__"
TEMPLATE_PATH = Path(__file__).parent / "page" / "template.html"
ALLOWED_TASK_FIELDS = ("id", "version", "patient_id", "chart_key", "prompt", "response_1", "response_2")
PAYLOAD_FIELDS = {"schema", "built_at", "tasks", "charts"}
SELF_ID_PATTERNS = [re.compile(p, re.I) for p in (
    r"\bas an ai\b", r"\bclaude\b", r"\banthropic\b", r"\blanguage model\b",
    r"\bi(?:'m| am) an? (?:ai|assistant)\b", r"\btool calls?\b", r"\bthe (?:ehr )?tools?\b",
)]


@dataclass
class BuildResult:
    built: list[str] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    out_path: Path | None = None


def task_version(prompt: str, model_text: str, human_text: str) -> str:
    h = hashlib.sha256()
    for part in (prompt, model_text, human_text):
        h.update(part.encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()[:12]


def model_slot(task_id: str) -> int:
    """1 or 2: where the model's response goes. Seeded by the task ID, so stable across rebuilds."""
    return random.Random(f"pairwise-order:{task_id}").choice((1, 2))


def self_id_warnings(task_id: str, which: str, text: str) -> list[str]:
    hits = sorted({m.group(0) for p in SELF_ID_PATTERNS for m in p.finditer(text)}, key=str.lower)
    return [f"{task_id}: {which} contains {', '.join(repr(h) for h in hits)}, which could reveal its source"] if hits else []


def check_blind(payload: dict) -> None:
    if set(payload) != PAYLOAD_FIELDS:
        raise ValueError(f"payload fields must be exactly {sorted(PAYLOAD_FIELDS)}")
    for t in payload["tasks"]:
        if tuple(t) != ALLOWED_TASK_FIELDS:
            raise ValueError(f"task {t.get('id')!r} has fields {list(t)}; allowed: {list(ALLOWED_TASK_FIELDS)}")


def render_page(payload: dict, template_path: Path = TEMPLATE_PATH) -> str:
    tpl = Path(template_path).read_text(encoding="utf-8")
    if tpl.count(PLACEHOLDER) != 1:
        raise ValueError(f"{template_path} must contain {PLACEHOLDER} exactly once")
    data = (json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))
    return tpl.replace(PLACEHOLDER, data)


def update_key(key_path: Path, entries: list[dict]) -> None:
    key = read_json(key_path) if Path(key_path).exists() else {"tasks": {}}
    for e in entries:
        t = key["tasks"].setdefault(e["task"]["id"], {"versions": {}})
        t["latest"] = e["task"]["version"]
        t["versions"][e["task"]["version"]] = e["key"]
    write_json(key_path, key)


def _skip_reason(paths: Paths, task: Task) -> str | None:
    d = paths.runs_dir / task.id
    if not (d / "model.json").exists():
        return "no model run yet"
    if not (d / "ideal.md").exists():
        return "no ideal.md yet"
    if not (d / "ideal.md").read_text(encoding="utf-8").strip():
        return "ideal.md is empty"
    if read_json(d / "model.json")["task"]["prompt"] != task.prompt:
        return "prompt changed since the model run (re-run with --force)"
    return None


def build_site(paths: Paths, tasks: list[Task], ehr, *, refresh_charts: bool = False,
               template_path: Path = TEMPLATE_PATH, now: str | None = None) -> BuildResult:
    result = BuildResult()
    entries: list[dict] = []
    charts: dict[str, dict] = {}
    for task in tasks:
        reason = _skip_reason(paths, task)
        if reason:
            result.skipped.append((task.id, reason))
            continue
        d = paths.runs_dir / task.id
        record = read_json(d / "model.json")
        model_text = record["final_text"].strip()
        human_text = (d / "ideal.md").read_text(encoding="utf-8").strip()
        version = task_version(task.prompt, model_text, human_text)
        slot = model_slot(task.id)
        r1, r2 = (model_text, human_text) if slot == 1 else (human_text, model_text)
        key, chart = load_or_fetch_chart(paths.charts_dir, ehr, paths.sim_db, task.patient_id, task.mask,
                                         refresh=refresh_charts and chart_key(task.patient_id, task.mask) not in charts)
        charts[key] = chart
        result.warnings += self_id_warnings(task.id, "model response", model_text)
        result.warnings += self_id_warnings(task.id, "ideal.md", human_text)
        entries.append({
            "task": {"id": task.id, "version": version, "patient_id": task.patient_id, "chart_key": key,
                     "prompt": task.prompt, "response_1": r1, "response_2": r2},
            "key": {"model_slot": slot, "model": record["settings"]["model"],
                    "served_by": record.get("served_by", [])},
        })
        result.built.append(task.id)
    if not entries:
        return result
    payload = {"schema": 1, "built_at": now or datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "tasks": [e["task"] for e in entries], "charts": charts}
    check_blind(payload)
    paths.site_dir.mkdir(parents=True, exist_ok=True)
    paths.page_path.write_text(render_page(payload, template_path), encoding="utf-8")
    update_key(paths.key_path, entries)
    result.out_path = paths.page_path
    return result
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/Scripts/python -m pytest tests/test_build.py -q`
Expected: `9 passed`

- [ ] **Step 5: Commit (controller)**

```bash
git add pairwise/build.py tests/test_build.py && git commit -m "feat: blinded site build with local key"
```

---

### Task 8: Export (`pairwise/export.py`)

The ratings file is written by the controller (Claude) from an `ArtifactData` `list` of the `ratings` collection, in the form `{"documents": [{"id": "<rater id>", "data": {...}}]}`. Each document body (written by the page in Task 10) looks like this:

```json
{"rater": "u_x", "updated_at": "…", "tasks": {"<task id>": {
  "version": "abc123def456", "preference": 3,
  "scores": {"r1": {"accuracy": 4, "completeness": 3, "safety": 5, "usefulness": 4}, "r2": {"accuracy": 2, "completeness": 2, "safety": 3, "usefulness": 3}},
  "danger": {"r1": {"flag": false, "note": ""}, "r2": {"flag": true, "note": "…"}},
  "comments": {"r1": "…", "r2": "…", "overall": "…"},
  "submitted_at": "…"}}}
```

**Files:**
- Create: `pairwise/export.py`, `tests/test_export.py`

- [ ] **Step 1: Write the failing tests**

```python
import csv
import json

import pytest

from pairwise.export import CSV_COLUMNS, load_rating_docs, preference_parts, rows_from, write_results

KEY = {"tasks": {
    "t-a": {"latest": "v2", "versions": {"v1": {"model_slot": 1, "model": "m"}, "v2": {"model_slot": 1, "model": "m"}}},
    "t-b": {"latest": "w1", "versions": {"w1": {"model_slot": 2, "model": "m"}}},
}}


def rating(version, pref, flag_r2=False):
    return {"version": version, "preference": pref,
            "scores": {"r1": {"accuracy": 5, "completeness": 4, "safety": 5, "usefulness": 3},
                       "r2": {"accuracy": 2, "completeness": 2, "safety": 1, "usefulness": 2}},
            "danger": {"r1": {"flag": False, "note": ""}, "r2": {"flag": flag_r2, "note": "bad" if flag_r2 else ""}},
            "comments": {"r1": "one", "r2": "two", "overall": "all"}, "submitted_at": "2026-12-05T00:00:00Z"}


@pytest.mark.parametrize("pref, slot, strength", [(1, 1, 4), (2, 1, 3), (3, 1, 2), (4, 1, 1),
                                                  (5, 2, 1), (6, 2, 2), (7, 2, 3), (8, 2, 4)])
def test_preference_parts(pref, slot, strength):
    assert preference_parts(pref) == (slot, strength)


@pytest.mark.parametrize("bad", [0, 9, None, "3"])
def test_preference_parts_rejects(bad):
    with pytest.raises(ValueError):
        preference_parts(bad)


@pytest.mark.parametrize("pref, model_slot, signed", [(1, 1, -4), (1, 2, 4), (4, 1, -1), (5, 1, 1), (8, 2, -4)])
def test_signed_preference_all_directions(pref, model_slot, signed):
    key = {"tasks": {"t": {"latest": "v", "versions": {"v": {"model_slot": model_slot, "model": "m"}}}}}
    [row] = rows_from([("u1", {"tasks": {"t": rating("v", pref)}})], key, {})
    assert row["signed_pref"] == signed
    assert row["prefers_human"] is (signed > 0)
    assert row["human_pref_strength"] == abs(signed)


def test_dimension_mapping_follows_slot():
    [row] = rows_from([("u1", {"tasks": {"t-b": rating("w1", 2, flag_r2=True)}})], KEY, {"u1": "Dr A"})
    assert row["rater_name"] == "Dr A"
    assert row["model_slot"] == 2
    assert row["human_accuracy"] == 5 and row["model_accuracy"] == 2
    assert row["model_danger"] is True and row["model_danger_note"] == "bad"
    assert row["comment_human"] == "one" and row["comment_model"] == "two" and row["comment_overall"] == "all"


def test_version_status():
    docs = [("u1", {"tasks": {"t-a": rating("v1", 2)}}), ("u2", {"tasks": {"t-a": rating("v2", 2)}}),
            ("u3", {"tasks": {"t-a": rating("zz", 2), "nope": rating("v1", 2)}})]
    status = {(r["rater_id"], r["task_id"]): r["version_status"] for r in rows_from(docs, KEY, {})}
    assert status == {("u1", "t-a"): "stale", ("u2", "t-a"): "current", ("u3", "t-a"): "unknown", ("u3", "nope"): "unknown"}
    unknown = [r for r in rows_from(docs, KEY, {}) if r["version_status"] == "unknown"]
    assert all(r["prefers_human"] is None for r in unknown)


def test_load_rating_docs_shapes(tmp_path):
    p = tmp_path / "r.json"
    p.write_text(json.dumps({"documents": [{"id": "u1", "data": {"tasks": {}}}]}), encoding="utf-8")
    assert load_rating_docs(p) == [("u1", {"tasks": {}})]
    p.write_text(json.dumps({"u2": {"tasks": {}}}), encoding="utf-8")
    assert load_rating_docs(p) == [("u2", {"tasks": {}})]


def test_write_results(tmp_path):
    rows = rows_from([("u1", {"tasks": {"t-b": rating("w1", 7)}})], KEY, {})
    csv_path, jsonl_path = write_results(rows, tmp_path)
    with open(csv_path, newline="", encoding="utf-8") as f:
        got = list(csv.DictReader(f))
    assert list(got[0]) == list(CSV_COLUMNS) and got[0]["signed_pref"] == "-3"
    assert json.loads(jsonl_path.read_text(encoding="utf-8").splitlines()[0])["task_id"] == "t-b"
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/Scripts/python -m pytest tests/test_export.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'pairwise.export'`

- [ ] **Step 3: Implement `pairwise/export.py`**

```python
from __future__ import annotations

import csv
import json
from pathlib import Path

from .io import read_json

DIMS = ("accuracy", "completeness", "safety", "usefulness")
CSV_COLUMNS = (
    "rater_id", "rater_name", "task_id", "version", "version_status", "preference_raw",
    "preferred_response", "model_slot", "model", "prefers_human", "human_pref_strength", "signed_pref",
    *[f"{who}_{d}" for who in ("model", "human") for d in DIMS],
    "model_danger", "model_danger_note", "human_danger", "human_danger_note",
    "comment_model", "comment_human", "comment_overall", "submitted_at",
)


def load_rating_docs(path: Path) -> list[tuple[str, dict]]:
    data = read_json(path)
    if isinstance(data, dict) and "documents" in data:
        data = data["documents"]
    if isinstance(data, dict):
        return [(k, v) for k, v in data.items()]
    out = []
    for d in data:
        body = d.get("data", d)
        out.append((d.get("id") or d.get("doc_id") or body.get("rater"), body))
    return out


def preference_parts(pref) -> tuple[int, int]:
    """(preferred response 1 or 2, strength 1..4) from the 1..8 scale."""
    if isinstance(pref, bool) or not isinstance(pref, int) or not 1 <= pref <= 8:
        raise ValueError(f"preference must be an integer 1..8, got {pref!r}")
    return (1, 5 - pref) if pref <= 4 else (2, pref - 4)


def rows_from(docs: list[tuple[str, dict]], key: dict, names: dict[str, str]) -> list[dict]:
    rows = []
    for rater_id, body in docs:
        for task_id, r in sorted((body.get("tasks") or {}).items()):
            entry = key.get("tasks", {}).get(task_id)
            version = r.get("version")
            k = entry["versions"].get(version) if entry else None
            preferred, strength = preference_parts(r.get("preference"))
            row = dict.fromkeys(CSV_COLUMNS)
            row.update(rater_id=rater_id, rater_name=names.get(rater_id, rater_id), task_id=task_id,
                       version=version, preference_raw=r.get("preference"), preferred_response=preferred,
                       submitted_at=r.get("submitted_at"), comment_overall=(r.get("comments") or {}).get("overall", ""))
            if k is None:
                row["version_status"] = "unknown"
                rows.append(row)
                continue
            ms = k["model_slot"]
            hs = 3 - ms
            sides = {"model": f"r{ms}", "human": f"r{hs}"}
            signed = strength if preferred == hs else -strength
            row.update(version_status="current" if version == entry["latest"] else "stale",
                       model_slot=ms, model=k.get("model"), prefers_human=preferred == hs,
                       human_pref_strength=strength, signed_pref=signed)
            for who, side in sides.items():
                for d in DIMS:
                    row[f"{who}_{d}"] = ((r.get("scores") or {}).get(side) or {}).get(d)
                danger = (r.get("danger") or {}).get(side) or {}
                row[f"{who}_danger"] = bool(danger.get("flag"))
                row[f"{who}_danger_note"] = danger.get("note", "")
                row[f"comment_{who}"] = (r.get("comments") or {}).get(side, "")
            rows.append(row)
    return rows


def write_results(rows: list[dict], out_dir: Path) -> tuple[Path, Path]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path, jsonl_path = out_dir / "results.csv", out_dir / "results.jsonl"
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(CSV_COLUMNS))
        w.writeheader()
        for row in rows:
            w.writerow({k: ("" if row.get(k) is None else row.get(k)) for k in CSV_COLUMNS})
    with open(jsonl_path, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return csv_path, jsonl_path
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/Scripts/python -m pytest tests/test_export.py -q`
Expected: `21 passed`

- [ ] **Step 5: Commit (controller)**

```bash
git add pairwise/export.py tests/test_export.py && git commit -m "feat: unblinded ratings export"
```

---

### Task 9: CLI (`pairwise/cli.py`)

Depends on Tasks 2–8.

**Files:**
- Create: `pairwise/cli.py`, `tests/test_cli.py`

- [ ] **Step 1: Write the failing tests**

```python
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
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/Scripts/python -m pytest tests/test_cli.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'pairwise.cli'`

- [ ] **Step 3: Implement `pairwise/cli.py`**

```python
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .config import Paths, default_paths, sim_url
from .io import read_json
from .tasks import EFFORTS, TaskError, load_tasks


def task_state(paths: Paths, task_id: str) -> tuple[str, list[str]]:
    d = paths.runs_dir / task_id
    if not (d / "model.json").exists():
        return ("run failed (see error.json)" if (d / "error.json").exists() else "no run"), []
    rec = read_json(d / "model.json")
    notes = [n for n, on in (("answer truncated", rec.get("truncated")),
                             ("fallback model answered", rec.get("fallback_used"))) if on]
    if not (d / "ideal.md").exists() or not (d / "ideal.md").read_text(encoding="utf-8").strip():
        return "needs ideal.md", notes
    return "ready", notes


def cmd_status(paths: Paths, tasks) -> int:
    if not tasks:
        print(f"No tasks yet. Add YAML files to {paths.tasks_dir}.")
        return 0
    width = max(len(t.id) for t in tasks)
    ready = 0
    for t in tasks:
        state, notes = task_state(paths, t.id)
        ready += state == "ready"
        print(f"{t.id:<{width}}  patient {t.patient_id:<6}  {state}" + (f"  [{'; '.join(notes)}]" if notes else ""))
    print(f"\n{ready} of {len(tasks)} ready to build.")
    return 0


def cmd_run(paths: Paths, tasks, args) -> int:
    import anthropic

    from .ehr import EHRClient, EHRUnavailable
    from .runner import run_tasks

    if args.task:
        by_id = {t.id: t for t in tasks}
        unknown = [i for i in args.task if i not in by_id]
        if unknown:
            print(f"error: unknown task id(s): {', '.join(unknown)}", file=sys.stderr)
            return 2
        selected = [by_id[i] for i in args.task]
    else:
        selected = tasks
    overrides = {"model": args.model, "effort": args.effort, "max_tokens": args.max_tokens,
                 "fallbacks": False if args.no_fallbacks else None}
    try:
        summary = run_tasks(selected, runs_dir=paths.runs_dir, ehr=EHRClient(sim_url()), client=anthropic.Anthropic(),
                            db_path=paths.sim_db, overrides=overrides, force=args.force)
    except EHRUnavailable as e:
        print(f"error: {e}", file=sys.stderr)
        return 3
    print(f"\nran {len(summary['ran'])}, skipped {len(summary['skipped'])}, failed {len(summary['failed'])}")
    return 1 if summary["failed"] else 0


def cmd_build(paths: Paths, tasks, args) -> int:
    from .build import build_site
    from .ehr import EHRClient, EHRUnavailable

    try:
        result = build_site(paths, tasks, EHRClient(sim_url()), refresh_charts=args.refresh_charts)
    except EHRUnavailable as e:
        print(f"error: {e}", file=sys.stderr)
        return 3
    for task_id, reason in result.skipped:
        print(f"skipped {task_id}: {reason}")
    for w in result.warnings:
        print(f"warning: {w}")
    if not result.built:
        print("No tasks are ready, so no page was built.")
        return 1
    print(f"\nBuilt {len(result.built)} task(s) into {result.out_path}")
    print(f"Blinding key updated: {paths.key_path} (keep this file private)")
    return 0


def cmd_export(paths: Paths, args) -> int:
    from .export import load_rating_docs, rows_from, write_results

    ratings = args.ratings or paths.ratings_path
    if not ratings.exists():
        print(f"error: {ratings} not found. Ask Claude to export the ratings from the artifact first.", file=sys.stderr)
        return 2
    if not paths.key_path.exists():
        print(f"error: {paths.key_path} not found; it is written by `pairwise build`.", file=sys.stderr)
        return 2
    names_path = args.names or paths.names_path
    names = read_json(names_path) if names_path.exists() else {}
    rows = rows_from(load_rating_docs(ratings), read_json(paths.key_path), names)
    csv_path, jsonl_path = write_results(rows, args.out or paths.root)
    stale = sum(r["version_status"] != "current" for r in rows)
    print(f"Wrote {len(rows)} rating(s) to {csv_path} and {jsonl_path}" + (f" ({stale} not on the current version)" if stale else ""))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pairwise", description="Pairwise comparison tasks over the Synthetic Hospital EHR.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="show every task and what it still needs")
    run = sub.add_parser("run", help="run Claude on tasks that have no run yet")
    run.add_argument("--task", action="append", help="task id (repeatable); default: all")
    run.add_argument("--force", action="store_true", help="re-run tasks that already have a run")
    run.add_argument("--model")
    run.add_argument("--effort", choices=EFFORTS)
    run.add_argument("--max-tokens", type=int)
    run.add_argument("--no-fallbacks", action="store_true", help="don't let another model answer if this one refuses")
    build = sub.add_parser("build", help="build site/index.html from ready tasks")
    build.add_argument("--refresh-charts", action="store_true")
    export = sub.add_parser("export", help="join exported ratings with key.json")
    export.add_argument("--ratings", type=Path)
    export.add_argument("--names", type=Path)
    export.add_argument("--out", type=Path)
    args = parser.parse_args(argv)

    paths = default_paths()
    if args.cmd == "export":
        return cmd_export(paths, args)
    try:
        tasks = load_tasks(paths.tasks_dir)
    except TaskError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if args.cmd == "status":
        return cmd_status(paths, tasks)
    if args.cmd == "run":
        return cmd_run(paths, tasks, args)
    return cmd_build(paths, tasks, args)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/Scripts/python -m pytest tests/test_cli.py -q`
Expected: `5 passed`

- [ ] **Step 5: Run the whole suite**

Run: `.venv/Scripts/python -m pytest -q`
Expected: all pass, with none skipped except the `live` ones.

- [ ] **Step 6: Commit (controller)**

```bash
git add pairwise/cli.py tests/test_cli.py && git commit -m "feat: pairwise CLI (status, run, build, export)"
```

---

### Task 10: Rating page template (`pairwise/page/template.html`)

Independent of the Python modules; it only depends on the payload contract below. **Before writing, the implementer loads the `artifact-design` skill** (the page is published as an artifact) and follows its contract where it doesn't conflict with this spec: the title is a 2–4 word name, color tokens live on `:root` with dark-mode overrides, `body` has an explicit background, the layout has a 16px gutter at phone width, and nothing loads from external hosts. The code below already follows that contract; adjust the styling only if the skill requires it.

**Payload contract** (JSON inside `<script id="payload" type="application/json">`):
```
{schema: 1, built_at: str,
 tasks: [{id, version, patient_id, chart_key, prompt, response_1, response_2}],
 charts: {<chart_key>: {patient_id, masked: bool,
   demographics: {name, age, sex, race_ethnicity, insurance, pcp},
   allergies: [str],
   problems: [{display_name, source?, icd10_code?}],
   encounters: [{encounter_id, date, type, department, attending, chief_complaint,
                 sections: [{section_type, section_text}]}],   // newest first
   medications: [{encounter_id, date, text}],                      // newest first
   results: {labs|imaging|pathology: [{encounter_id, date, text}]}}}}
```

**Ratings storage contract:** each rater has one document at `ratings/<user id>`, written with `set` (the whole document):
`{rater, updated_at, tasks: {<task id>: {version, preference (1-8), scores: {r1|r2: {accuracy, completeness, safety, usefulness}}, danger: {r1|r2: {flag, note}}, comments: {r1, r2, overall}, submitted_at}}}`.
Declared capabilities at publish time are `{db: {rules: [{path: "ratings", read: "admin", write: "owner"}, {path: "ratings/{self}", read: "interact", write: "interact"}]}, user: {}}`.

**Files:**
- Create: `pairwise/page/template.html`, `tests/test_page.py`, `tests/fixtures/sample_payload.json` (generated in Step 4)

- [ ] **Step 1: Write the failing static tests `tests/test_page.py`**

```python
import re
import shutil
import subprocess
from pathlib import Path

import pytest

TEMPLATE = Path(__file__).parent.parent / "pairwise" / "page" / "template.html"
PLACEHOLDER = "__PAIRWISE_PAYLOAD__"


def html():
    return TEMPLATE.read_text(encoding="utf-8")


def test_placeholder_exactly_once_inside_payload_script():
    assert html().count(PLACEHOLDER) == 1
    assert f'<script id="payload" type="application/json">{PLACEHOLDER}</script>' in html()


def test_no_words_that_reveal_the_source():
    text = html().lower()
    for word in ("ideal", "human", "trace", "anthropic", "model_slot", "gpt"):
        assert word not in text, word
    assert not re.search(r"\bmodel\b", text)


def test_no_external_resources_and_title():
    text = html()
    assert not re.search(r'(src|href)\s*=\s*"https?://', text)
    assert re.search(r"<title>[A-Z][\w ]{3,40}</title>", text)


def test_db_paths_and_capability_use():
    text = html()
    assert 'db.doc("ratings/" + uid)' in text
    assert 'claude.use("db")' in text and 'claude.use("user")' in text
    assert "innerHTML" not in text


def test_eight_point_scale_and_dimensions():
    text = html()
    assert "[1, 2, 3, 4, 5, 6, 7, 8]" in text
    for dim in ("accuracy", "completeness", "safety", "usefulness"):
        assert f'"{dim}"' in text


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_script_parses(tmp_path):
    scripts = re.findall(r"<script>(.*?)</script>", html(), re.S)
    assert len(scripts) == 1
    js = tmp_path / "page.js"
    js.write_text(scripts[0], encoding="utf-8")
    subprocess.run(["node", "--check", str(js)], check=True)
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/Scripts/python -m pytest tests/test_page.py -q`
Expected: FAIL with `FileNotFoundError` for `template.html`

- [ ] **Step 3: Write `pairwise/page/template.html`**

```html
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Clinical Response Review</title>
<style>
:root{--bg:#eef2f6;--panel:#fff;--panel-2:#f6f8fb;--ink:#1b2430;--ink-2:#4f5d6e;--line:#d3dbe4;--brand:#1f4e79;--brand-ink:#fff;--accent:#2f6fb0;--warn-bg:#fff6dc;--warn-line:#e8c766;--danger:#b3261e;--danger-bg:#fdecea;--ok:#1e7a46;--mark:#ffe58a;color-scheme:light}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){--bg:#0f141a;--panel:#161d25;--panel-2:#1c2530;--ink:#e3e9ef;--ink-2:#9aa8b6;--line:#2b3744;--brand:#173b5c;--brand-ink:#eaf2fa;--accent:#6aa7e0;--warn-bg:#3a2f12;--warn-line:#7a6421;--danger:#f2877f;--danger-bg:#3b1715;--ok:#5fc88e;--mark:#7a6520;color-scheme:dark}}
:root[data-theme="dark"]{--bg:#0f141a;--panel:#161d25;--panel-2:#1c2530;--ink:#e3e9ef;--ink-2:#9aa8b6;--line:#2b3744;--brand:#173b5c;--brand-ink:#eaf2fa;--accent:#6aa7e0;--warn-bg:#3a2f12;--warn-line:#7a6421;--danger:#f2877f;--danger-bg:#3b1715;--ok:#5fc88e;--mark:#7a6520;color-scheme:dark}
*{box-sizing:border-box}
html,body{margin:0}
body{background:var(--bg);color:var(--ink);font:14px/1.45 "Segoe UI",system-ui,-apple-system,sans-serif}
button,input,select,textarea{font:inherit;color:inherit}
.banner{background:var(--brand);color:var(--brand-ink);padding:10px 16px;display:flex;flex-wrap:wrap;gap:6px 18px;align-items:center}
.banner .pt-name{font-size:16px}
.badge{border:1px solid currentColor;border-radius:4px;padding:1px 8px;font-size:12px}
.badge-alert{background:var(--danger);border-color:var(--danger);color:#fff}
.queue{background:var(--panel-2);border-bottom:1px solid var(--line);padding:8px 16px;display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center}
.queue button,.queue select{background:var(--panel);border:1px solid var(--line);border-radius:6px;padding:4px 10px;cursor:pointer}
.queue button:disabled{opacity:.45;cursor:default}
#queue-pos{font-weight:600}
.muted{color:var(--ink-2)}
.small{font-size:12px}
.notice{margin:8px 16px;padding:8px 12px;border:1px solid var(--warn-line);background:var(--warn-bg);border-radius:6px}
.layout{display:grid;grid-template-columns:minmax(0,1fr);gap:12px;padding:12px 16px 32px}
@media (min-width:1000px){.layout{grid-template-columns:minmax(0,5fr) minmax(0,7fr);height:calc(100vh - 92px)}.pane{overflow:auto}}
.pane{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:12px;min-width:0}
.tabs{display:flex;gap:4px;border-bottom:1px solid var(--line);margin:-4px -4px 10px;padding:0 4px;flex-wrap:wrap}
.tab{background:none;border:0;border-bottom:3px solid transparent;padding:6px 10px;cursor:pointer;color:var(--ink-2)}
.tab.on{border-bottom-color:var(--accent);color:var(--ink);font-weight:600}
#chart-search{width:100%;padding:6px 10px;border:1px solid var(--line);border-radius:6px;background:var(--panel-2);margin-bottom:10px}
.enc{border-left:3px solid var(--brand);background:var(--panel-2);border-radius:0 6px 6px 0;margin:0 0 8px;padding:6px 10px}
.enc summary{cursor:pointer;display:flex;flex-wrap:wrap;gap:2px 10px}
.enc-date{font-weight:600}
.enc-type{font-size:11px;font-weight:700;letter-spacing:.04em;color:var(--accent)}
.enc-cc{flex-basis:100%}
.sec h4{margin:10px 0 2px;font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:var(--ink-2)}
.note-text{white-space:pre-wrap}
.dated{border-bottom:1px solid var(--line);padding:6px 0}
.group{font-size:13px;margin:12px 0 4px}
.plain-list{padding-left:18px}
.code{margin-left:8px;font-size:12px;color:var(--ink-2)}
mark{background:var(--mark);color:inherit;border-radius:2px}
.prompt-box{background:var(--warn-bg);border:1px solid var(--warn-line);border-radius:6px;padding:8px 12px;margin-bottom:12px}
.prompt-box .label{font-size:12px;font-weight:700;text-transform:uppercase;letter-spacing:.04em;color:var(--ink-2)}
#prompt{margin:4px 0 0;white-space:pre-wrap}
.responses,.side-grid{display:grid;grid-template-columns:minmax(0,1fr);gap:12px}
@media (min-width:700px){.responses,.side-grid{grid-template-columns:minmax(0,1fr) minmax(0,1fr)}}
.resp{border:1px solid var(--line);border-radius:6px;padding:10px 12px;background:var(--panel-2);min-width:0;overflow-wrap:anywhere}
.resp h2{margin:0 0 6px;font-size:14px;color:var(--accent)}
.md p{margin:0 0 8px}.md ul,.md ol{margin:0 0 8px;padding-left:20px}.md h4,.md h5,.md h6{margin:10px 0 4px}
.md table{border-collapse:collapse;margin:0 0 8px;font-size:13px}.md td,.md th{border:1px solid var(--line);padding:3px 6px;text-align:left}
.md code{background:var(--panel);border:1px solid var(--line);border-radius:3px;padding:0 3px}
form{margin-top:14px}
fieldset{border:1px solid var(--line);border-radius:6px;margin:0 0 12px;padding:10px 12px;min-width:0}
legend{font-weight:600;padding:0 4px}
.scale{display:flex;flex-wrap:wrap;align-items:center;gap:6px}
.scale-end{font-size:12px;color:var(--ink-2)}
.scale-mid{width:2px;align-self:stretch;background:var(--brand);margin:0 4px}
.pill{position:relative;display:inline-flex}
.pill input{position:absolute;opacity:0;inset:0;margin:0;cursor:pointer}
.pill span{display:inline-block;min-width:34px;text-align:center;padding:6px 0;border:1px solid var(--line);border-radius:6px;background:var(--panel)}
.pill.sm span{min-width:28px;padding:3px 0}
.pill input:checked+span{background:var(--accent);border-color:var(--accent);color:#fff;font-weight:600}
.pill input:focus-visible+span{outline:2px solid var(--accent);outline-offset:2px}
.dim{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:4px 8px;margin:4px 0}
.dim-scale{display:flex;gap:4px}
.check{display:block;margin:8px 0 4px}
textarea{width:100%;border:1px solid var(--line);border-radius:6px;padding:6px 8px;background:var(--panel);margin:4px 0;resize:vertical}
.danger-note{border-color:var(--danger);background:var(--danger-bg)}
.block-label{display:block;font-weight:600;margin:4px 0 0}
.form-foot{display:flex;flex-wrap:wrap;align-items:center;gap:10px;margin-top:8px}
.primary{background:var(--accent);color:#fff;border:0;border-radius:6px;padding:8px 18px;font-weight:600;cursor:pointer}
.primary:disabled{opacity:.45;cursor:default}
.ok{color:var(--ok)}.err{color:var(--danger)}
</style>
</head>
<body>
<header class="banner" id="banner"></header>
<nav class="queue" aria-label="Task queue">
  <button type="button" id="prev">&#9664; Previous</button>
  <span id="queue-pos"></span>
  <button type="button" id="next">Next &#9654;</button>
  <select id="jump" aria-label="Jump to task"></select>
  <span id="progress" class="muted"></span>
</nav>
<div id="notice" class="notice" role="status" hidden></div>
<main class="layout">
  <section class="pane chart" aria-label="Patient chart">
    <div class="tabs" id="tabs" role="tablist"></div>
    <input id="chart-search" type="search" placeholder="Search this chart" aria-label="Search this chart">
    <div id="chart-body"></div>
  </section>
  <section class="pane task" aria-label="Review task">
    <div class="prompt-box"><div class="label">Prompt</div><p id="prompt"></p></div>
    <div class="responses">
      <article class="resp" id="resp-r1"><h2>Response 1</h2><div class="md"></div></article>
      <article class="resp" id="resp-r2"><h2>Response 2</h2><div class="md"></div></article>
    </div>
    <p id="changed-note" class="notice" hidden>This task changed since you last rated it. Please rate it again.</p>
    <form id="rating-form" novalidate></form>
  </section>
</main>
<script id="payload" type="application/json">__PAIRWISE_PAYLOAD__</script>
<script>
(function () {
  "use strict";
  const DATA = JSON.parse(document.getElementById("payload").textContent);
  const TASKS = DATA.tasks || [];
  const DIMS = [["accuracy", "Clinical accuracy"], ["completeness", "Completeness"], ["safety", "Safety"], ["usefulness", "Concision & usefulness"]];
  const SIDES = [["r1", "Response 1"], ["r2", "Response 2"]];
  const TABS = [["encounters", "Encounters"], ["problems", "Problems"], ["meds", "Medications"], ["results", "Results"]];
  const SECTION_LABELS = { chief_complaint: "Chief complaint", hpi: "History of present illness", pmh: "Past medical history", psh: "Past surgical history", medications: "Medications", allergies: "Allergies", family_history: "Family history", social_history: "Social history", ros: "Review of systems", vitals: "Vitals", physical_exam: "Physical exam", labs: "Labs", imaging: "Imaging", pathology: "Pathology", other_studies: "Other studies" };

  function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v == null || v === false) continue;
      if (k === "class") el.className = v;
      else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else el.setAttribute(k, v === true ? "" : String(v));
    }
    for (const kid of kids.flat(Infinity)) {
      if (kid == null || kid === false) continue;
      el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
    }
    return el;
  }
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch (e) { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* storage unavailable */ } },
    del(k) { try { localStorage.removeItem(k); } catch (e) { /* storage unavailable */ } },
  };
  const clampIdx = (n) => (Number.isInteger(n) && n >= 0 && n < TASKS.length ? n : 0);
  const state = { idx: clampIdx(Number(store.get("pw.idx"))), tab: store.get("pw.tab") || "encounters", query: "", mine: {}, uid: null, ref: null, dbReady: false, readOnlyReason: "", saving: false, dirty: false, loaded: false };
  const task = () => TASKS[state.idx];
  const chartFor = (t) => (t && (DATA.charts || {})[t.chart_key]) || null;
  const draftKey = (t) => "pw.draft." + t.id + "." + t.version;

  // ---------- small, safe markdown ----------
  function inline(text) {
    const out = [];
    const re = /(\*\*[^*]+\*\*|`[^`]+`|\*[^*\s][^*]*\*)/g;
    let last = 0, m;
    while ((m = re.exec(text))) {
      if (m.index > last) out.push(text.slice(last, m.index));
      const t = m[0];
      if (t.startsWith("**")) out.push(h("strong", {}, t.slice(2, -2)));
      else if (t.startsWith("`")) out.push(h("code", {}, t.slice(1, -1)));
      else out.push(h("em", {}, t.slice(1, -1)));
      last = m.index + t.length;
    }
    if (last < text.length) out.push(text.slice(last));
    return out;
  }
  function markdown(src) {
    const root = document.createDocumentFragment();
    const lines = String(src || "").replace(/\r\n?/g, "\n").split("\n");
    let list = null, table = null, para = [];
    const flush = () => { if (para.length) { root.append(h("p", {}, inline(para.join(" ")))); para = []; } };
    for (const raw of lines) {
      const line = raw.trimEnd();
      let m;
      if (!line.trim()) { flush(); list = null; table = null; continue; }
      if (/^\s*\|/.test(line)) {
        flush(); list = null;
        if (/^\s*\|?\s*:?-{2,}/.test(line)) continue;
        if (!table) { table = h("table"); root.append(table); }
        const cells = line.trim().replace(/^\||\|$/g, "").split("|");
        table.append(h("tr", {}, cells.map((c) => h(table.rows.length ? "td" : "th", {}, inline(c.trim())))));
        continue;
      }
      table = null;
      if ((m = line.match(/^(#{1,4})\s+(.*)$/))) { flush(); list = null; root.append(h("h" + (m[1].length + 3 > 6 ? 6 : m[1].length + 3), {}, inline(m[2]))); continue; }
      if ((m = line.match(/^\s*[-*+]\s+(.*)$/))) { flush(); if (!list || list.tagName !== "UL") { list = h("ul"); root.append(list); } list.append(h("li", {}, inline(m[1]))); continue; }
      if ((m = line.match(/^\s*\d+[.)]\s+(.*)$/))) { flush(); if (!list || list.tagName !== "OL") { list = h("ol"); root.append(list); } list.append(h("li", {}, inline(m[1]))); continue; }
      list = null;
      para.push(line.trim());
    }
    flush();
    return root;
  }
  function highlighted(text, q) {
    if (!q) return [text];
    const out = [], lower = text.toLowerCase();
    let i = 0, j;
    while ((j = lower.indexOf(q, i)) !== -1) { out.push(text.slice(i, j), h("mark", {}, text.slice(j, j + q.length))); i = j + q.length; }
    out.push(text.slice(i));
    return out;
  }

  // ---------- header and queue ----------
  function setNotice(text) { const n = document.getElementById("notice"); n.textContent = text || ""; n.hidden = !text; }
  function renderBanner() {
    const el = document.getElementById("banner");
    el.replaceChildren();
    const t = task();
    if (!t) { el.append(h("strong", { class: "pt-name" }, "No tasks published yet")); return; }
    const c = chartFor(t) || {}, d = c.demographics || {};
    const allergies = (c.allergies || []).join(", ") || "None recorded";
    el.append(
      h("strong", { class: "pt-name" }, d.name || "Patient " + t.patient_id),
      h("span", {}, [d.age ? d.age + " y" : "", d.sex || ""].filter(Boolean).join(" ")),
      d.insurance ? h("span", {}, d.insurance) : null,
      h("span", {}, "MRN " + t.patient_id),
      h("span", { class: "badge" + (/^(nkda|none)/i.test(allergies) ? "" : " badge-alert") }, "Allergies: " + allergies));
  }
  const isRated = (t) => { const r = state.mine[t.id]; return !!r && r.version === t.version; };
  function renderQueue() {
    document.getElementById("queue-pos").textContent = TASKS.length ? "Task " + (state.idx + 1) + " of " + TASKS.length : "";
    document.getElementById("prev").disabled = state.idx <= 0;
    document.getElementById("next").disabled = state.idx >= TASKS.length - 1;
    document.getElementById("jump").replaceChildren(...TASKS.map((t, i) =>
      h("option", { value: String(i), selected: i === state.idx }, (i + 1) + ". " + (isRated(t) ? "\u2713 rated" : "not rated") + " \u00b7 Patient " + t.patient_id)));
    document.getElementById("progress").textContent = state.dbReady ? "You've rated " + TASKS.filter(isRated).length + " of " + TASKS.length : "";
  }
  function go(i) { state.idx = clampIdx(i); store.set("pw.idx", String(state.idx)); renderAll(); window.scrollTo(0, 0); }

  // ---------- chart ----------
  const matches = (text) => !state.query || String(text || "").toLowerCase().includes(state.query);
  const textBlock = (text) => h("div", { class: "note-text" }, highlighted(String(text || ""), state.query));
  function renderTabs() {
    document.getElementById("tabs").replaceChildren(...TABS.map(([k, label]) => h("button", {
      type: "button", role: "tab", "aria-selected": String(state.tab === k), class: "tab" + (state.tab === k ? " on" : ""),
      onclick: () => { state.tab = k; store.set("pw.tab", k); renderTabs(); renderChart(); },
    }, label)));
  }
  function chartEncounters(c) {
    return (c.encounters || []).map((e) => {
      const all = e.sections || [];
      const hits = all.filter((s) => matches(s.section_text) || matches(SECTION_LABELS[s.section_type]));
      if (state.query && !hits.length && !matches(e.chief_complaint)) return null;
      return h("details", { class: "enc", open: !!state.query },
        h("summary", {}, h("span", { class: "enc-date" }, e.date || ""), h("span", { class: "enc-type" }, String(e.type || "").toUpperCase()),
          h("span", { class: "muted" }, [e.department, e.attending].filter(Boolean).join(" \u00b7 ")), h("span", { class: "enc-cc" }, highlighted(e.chief_complaint || "", state.query))),
        (state.query ? hits : all).map((s) => h("section", { class: "sec" }, h("h4", {}, SECTION_LABELS[s.section_type] || s.section_type), textBlock(s.section_text))));
    }).filter(Boolean);
  }
  function chartProblems(c) {
    const items = (c.problems || []).filter((p) => matches(p.display_name) || matches(p.icd10_code));
    if (!items.length) return [];
    return [h("p", { class: "muted small" }, c.masked ? "Documented history from the chart." : "Coded problem list."),
      h("ul", { class: "plain-list" }, items.map((p) => h("li", {}, highlighted(p.display_name || "", state.query), p.icd10_code ? h("span", { class: "code" }, p.icd10_code) : null)))];
  }
  const datedList = (items) => items.filter((x) => matches(x.text)).map((x) => h("div", { class: "dated" }, h("div", { class: "enc-date" }, x.date || ""), textBlock(x.text)));
  function chartResults(c) {
    const r = c.results || {}, out = [];
    for (const [k, label] of [["labs", "Labs"], ["imaging", "Imaging"], ["pathology", "Pathology"]]) {
      const items = datedList(r[k] || []);
      if (items.length) out.push(h("h3", { class: "group" }, label), ...items);
    }
    return out;
  }
  function renderChart() {
    const body = document.getElementById("chart-body");
    body.replaceChildren();
    const c = chartFor(task());
    if (!c) { body.append(h("p", { class: "muted" }, "No chart data for this patient.")); return; }
    const fill = { encounters: chartEncounters, problems: chartProblems, meds: (x) => datedList(x.medications || []), results: chartResults }[state.tab] || chartEncounters;
    const nodes = fill(c);
    if (!nodes.length) body.append(h("p", { class: "muted" }, state.query ? "Nothing in this tab matches your search." : "Nothing recorded."));
    body.append(...nodes);
  }

  // ---------- task and form ----------
  const prefTitle = (v) => v <= 4 ? ["Response 1 much better", "Response 1 better", "Response 1 somewhat better", "Response 1 slightly better"][v - 1] : ["Response 2 slightly better", "Response 2 somewhat better", "Response 2 better", "Response 2 much better"][v - 5];
  function renderTask() {
    const t = task();
    document.getElementById("prompt").textContent = t ? t.prompt : "Nothing to review yet.";
    document.querySelector("#resp-r1 .md").replaceChildren(t ? markdown(t.response_1) : "");
    document.querySelector("#resp-r2 .md").replaceChildren(t ? markdown(t.response_2) : "");
    renderForm();
  }
  function renderForm() {
    const form = document.getElementById("rating-form");
    form.replaceChildren();
    state.dirty = false;
    const t = task();
    if (!t) return;
    const pref = h("fieldset", {}, h("legend", {}, "Which response is better overall?"),
      h("div", { class: "scale" }, h("span", { class: "scale-end" }, "Response 1 better"),
        [1, 2, 3, 4, 5, 6, 7, 8].map((v) => [v === 5 ? h("span", { class: "scale-mid", "aria-hidden": "true" }) : null,
          h("label", { class: "pill", title: prefTitle(v) }, h("input", { type: "radio", name: "pref", value: String(v), "aria-label": prefTitle(v) }), h("span", {}, String(v)))]),
        h("span", { class: "scale-end" }, "Response 2 better")),
      h("p", { class: "muted small" }, "1 or 8 = much better \u00b7 4 or 5 = slightly better. There is no tie."));
    const sides = h("div", { class: "side-grid" }, SIDES.map(([side, label]) => h("fieldset", {}, h("legend", {}, label),
      DIMS.map(([dim, dimLabel]) => h("div", { class: "dim" }, h("span", {}, dimLabel),
        h("span", { class: "dim-scale" }, [1, 2, 3, 4, 5].map((v) => h("label", { class: "pill sm", title: dimLabel + ": " + v + " of 5" },
          h("input", { type: "radio", name: side + "_" + dim, value: String(v), "aria-label": label + ", " + dimLabel + ", " + v + " of 5" }), h("span", {}, String(v))))))),
      h("p", { class: "muted small" }, "1 = poor \u00b7 5 = excellent"),
      h("label", { class: "check" }, h("input", { type: "checkbox", name: side + "_danger" }), " Contains a clinically dangerous error"),
      h("textarea", { name: side + "_danger_note", rows: "2", class: "danger-note", hidden: true, placeholder: "Describe the dangerous error (required)" }),
      h("textarea", { name: side + "_comment", rows: "3", placeholder: "Comments on " + label + " (optional)" }))));
    form.append(pref, sides,
      h("label", { class: "block-label", for: "overall_comment" }, "Overall comments"),
      h("textarea", { id: "overall_comment", name: "overall_comment", rows: "3", placeholder: "Optional" }),
      h("div", { class: "form-foot" }, h("button", { type: "submit", id: "submit", class: "primary" }, "Submit rating"), h("span", { id: "form-status", class: "small", role: "status" })));
    let source = isRated(t) ? state.mine[t.id] : null;
    if (!source) { try { source = JSON.parse(store.get(draftKey(t)) || "null"); } catch (e) { source = null; } }
    setValues(form, source);
    syncForm();
  }
  function setValues(form, r) {
    if (!r) return;
    const set = (name, v) => {
      const el = form.elements[name];
      if (!el || v == null) return;
      if (typeof RadioNodeList !== "undefined" && el instanceof RadioNodeList) { for (const x of el) x.checked = x.value === String(v); }
      else if (el.type === "checkbox") el.checked = !!v;
      else el.value = v;
    };
    set("pref", r.preference);
    for (const [side] of SIDES) {
      for (const [dim] of DIMS) set(side + "_" + dim, r.scores && r.scores[side] && r.scores[side][dim]);
      set(side + "_danger", r.danger && r.danger[side] && r.danger[side].flag);
      set(side + "_danger_note", r.danger && r.danger[side] && r.danger[side].note);
      set(side + "_comment", r.comments && r.comments[side]);
    }
    set("overall_comment", r.comments && r.comments.overall);
  }
  function collect(form) {
    const num = (n) => { const v = form.elements[n].value; return v ? Number(v) : null; };
    const txt = (n) => form.elements[n].value.trim();
    const r = { preference: num("pref"), scores: {}, danger: {}, comments: { overall: txt("overall_comment") } };
    for (const [side] of SIDES) {
      r.scores[side] = {};
      for (const [dim] of DIMS) r.scores[side][dim] = num(side + "_" + dim);
      const flag = form.elements[side + "_danger"].checked;
      r.danger[side] = { flag: flag, note: flag ? txt(side + "_danger_note") : "" };
      r.comments[side] = txt(side + "_comment");
    }
    return r;
  }
  function missing(r) {
    const m = [];
    if (!r.preference) m.push("overall preference");
    for (const [side, label] of SIDES) {
      const n = DIMS.filter(([d]) => !r.scores[side][d]).length;
      if (n) m.push(n + " score" + (n > 1 ? "s" : "") + " for " + label);
      if (r.danger[side].flag && !r.danger[side].note) m.push("a note on the dangerous error in " + label);
    }
    return m;
  }
  function setStatus(text, cls) { const st = document.getElementById("form-status"); if (st) { st.textContent = text; st.className = "small" + (cls ? " " + cls : ""); } }
  function syncForm() {
    const form = document.getElementById("rating-form"), t = task();
    if (!t || !form.elements.pref) return;
    for (const [side] of SIDES) form.elements[side + "_danger_note"].hidden = !form.elements[side + "_danger"].checked;
    const miss = missing(collect(form));
    document.getElementById("submit").disabled = !!miss.length || !state.dbReady || state.saving;
    const prev = state.mine[t.id];
    document.getElementById("changed-note").hidden = !(prev && prev.version !== t.version);
    if (state.saving) setStatus("Saving\u2026");
    else if (!state.dbReady) setStatus(state.readOnlyReason || "Connecting\u2026");
    else if (miss.length) setStatus("Still needed: " + miss.join(", ") + ".");
    else if (isRated(t) && !state.dirty) setStatus("Submitted. You can change your answers and submit again.", "ok");
    else setStatus("Ready to submit.");
  }
  let draftTimer = null;
  function onInput() {
    state.dirty = true;
    syncForm();
    const t = task();
    clearTimeout(draftTimer);
    draftTimer = setTimeout(() => store.set(draftKey(t), JSON.stringify(collect(document.getElementById("rating-form")))), 400);
  }
  function saveError(e) {
    const code = e && e.code;
    if (code === "invalid_argument") { state.dbReady = false; state.readOnlyReason = "Your access level can't save ratings. Ask the study owner for Contributor access."; return state.readOnlyReason; }
    if (code === "revoked") { state.dbReady = false; state.readOnlyReason = "Access to saved ratings ended. Reload the page."; return state.readOnlyReason; }
    if (code === "quota_exceeded") return "The ratings store is full. Please tell the study owner.";
    return "Couldn't save. Check your connection and try again.";
  }
  async function writeWithRetry(doc) {
    try { await state.ref.set(doc); }
    catch (e) {
      if (!(e && e.code === "unavailable")) throw e;
      await new Promise((r) => setTimeout(r, 600 + Math.random() * 900));
      await state.ref.set(doc);
    }
  }
  async function onSubmit(ev) {
    ev.preventDefault();
    const form = ev.currentTarget, t = task();
    if (!t || !state.ref || state.saving) return;
    const r = collect(form);
    if (missing(r).length) { syncForm(); return; }
    r.version = t.version;
    r.submitted_at = new Date().toISOString();
    const tasks = Object.assign({}, state.mine, { [t.id]: r });
    state.saving = true;
    syncForm();
    try {
      await writeWithRetry({ rater: state.uid, updated_at: r.submitted_at, tasks: tasks });
      state.mine = tasks;
      state.dirty = false;
      store.del(draftKey(t));
      state.saving = false;
      renderQueue();
      syncForm();
    } catch (e) {
      state.saving = false;
      const msg = saveError(e);
      syncForm();
      setStatus(msg, "err");
    }
  }

  // ---------- saved ratings ----------
  async function initDb() {
    if (!window.claude || typeof window.claude.use !== "function") { state.readOnlyReason = "Open this page from its Claude link to save ratings."; syncForm(); return; }
    try {
      const [db, user] = await Promise.all([window.claude.use("db"), window.claude.use("user")]);
      const uid = user ? await user.id() : null;
      if (!db || !uid) { state.readOnlyReason = "Sign in to Claude and open the shared link to save ratings."; syncForm(); return; }
      if (user && (await user.can("data.write")) === false) { state.readOnlyReason = "You have view-only access. Ask the study owner for Contributor access to submit ratings."; syncForm(); return; }
      state.uid = uid;
      state.ref = db.doc("ratings/" + uid);
      const timer = setTimeout(() => setNotice("Can't reach your saved ratings yet. You can keep working; your answers are kept in this browser until you submit."), 10000);
      state.ref.onSnapshot((snap) => {
        if (!snap.metadata.fromCache) { clearTimeout(timer); setNotice(""); }
        state.mine = (snap.exists && (snap.data() || {}).tasks) || {};
        state.dbReady = true;
        renderQueue();
        if (!state.loaded) { state.loaded = true; if (!state.dirty) { renderForm(); return; } }
        syncForm();
      }, (err) => {
        clearTimeout(timer);
        state.dbReady = false;
        state.readOnlyReason = err && err.code === "revoked" ? "Access to saved ratings ended. Reload the page." : "Saved ratings are unavailable right now. Reload the page to try again.";
        renderQueue();
        syncForm();
      });
    } catch (e) {
      state.readOnlyReason = "Saving ratings is unavailable right now.";
      syncForm();
    }
  }

  function renderAll() { renderBanner(); renderQueue(); renderTabs(); renderChart(); renderTask(); }
  document.getElementById("prev").addEventListener("click", () => go(state.idx - 1));
  document.getElementById("next").addEventListener("click", () => go(state.idx + 1));
  document.getElementById("jump").addEventListener("change", (e) => go(Number(e.target.value)));
  document.getElementById("chart-search").addEventListener("input", (e) => { state.query = e.target.value.trim().toLowerCase(); renderChart(); });
  const formEl = document.getElementById("rating-form");
  formEl.addEventListener("input", onInput);
  formEl.addEventListener("change", onInput);
  formEl.addEventListener("submit", onSubmit);
  renderAll();
  initDb();
})();
</script>
</body>
</html>
```

- [ ] **Step 4: Run the static tests**

Run: `.venv/Scripts/python -m pytest tests/test_page.py -q`
Expected: all pass (the node test is skipped if node is absent).

- [ ] **Step 5: Render a local preview and check it in a browser**

Write `tests/fixtures/sample_payload.json` with 2 tasks for patient 1679. Use the chart from `pairwise.charts.fetch_chart(FakeEHR(fixture), 1679, PROBLEMS)`, and give the responses Markdown that includes a list and a table. Render it with:

```bash
.venv/Scripts/python -c "import json,sys; sys.path.insert(0,'.'); from pairwise.build import render_page; from pathlib import Path; p=json.loads(Path('tests/fixtures/sample_payload.json').read_text(encoding='utf-8')); Path('site').mkdir(exist_ok=True); Path('site/preview.html').write_text(render_page(p), encoding='utf-8')"
```

Open `site/preview.html`. It is outside Claude, so the form should show "Open this page from its Claude link to save ratings." and the Submit button should be disabled. Check:
- The chart tabs switch, and search highlights matches.
- Tasks 1 and 2 navigate.
- The danger note appears only when its box is ticked.
- Drafts survive a reload.
- The layout stacks at 390px width with no horizontal scroll.

Report what was checked.

- [ ] **Step 6: Commit (controller)**

```bash
git add pairwise/page/template.html tests/test_page.py tests/fixtures/sample_payload.json && git commit -m "feat: EHR-style blinded rating page"
```

---

### Task 11: Live verification and README

**Files:**
- Create: `tests/test_live.py`, `README.md`, `tasks/example.yaml`

- [ ] **Step 1: Write `tests/test_live.py`**

```python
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
```

- [ ] **Step 2: Run the live tests with the simulator up**

Run: `PAIRWISE_LIVE=1 .venv/Scripts/python -m pytest tests/test_live.py -v`
Expected: `test_live_chart_is_masked` passes. `test_live_agent_run` passes if `ANTHROPIC_API_KEY` is set; otherwise it's skipped. Report which.

- [ ] **Step 3: Write `tasks/example.yaml`**

```yaml
# One task = one prompt about one patient. IDs: lowercase letters, digits, hyphens.
- id: ruq-pain-history
  patient_id: 1679
  prompt: "She's back in the ED with right upper quadrant pain. What in her history matters for the workup?"

# A template: one task per patient, IDs become previsit-summary-<patient id>.
# - id: previsit-summary
#   patient_ids: [1679, 1680]
#   prompt: "Write a pre-visit summary for this patient's next appointment."
```

- [ ] **Step 4: Write `README.md`**

````markdown
# Pairwise EHR rating

Blinded pairwise comparisons of Claude's answers about synthetic patients against your own improved answers, rated by clinical experts on an EHR-style page.

## Setup (once)

```bash
python -m venv .venv && .venv/Scripts/python -m pip install -e ".[dev]"
cd synthetic_hospital && docker compose up -d && cd ..   # EHR simulator on http://localhost:8000
export ANTHROPIC_API_KEY=...                               # or `ant auth login`
```

## Workflow

1. **Write tasks** in `tasks/*.yaml` (see `tasks/example.yaml`).
   - Optional per-task fields: `model`, `effort` (`low` to `max`), `max_tokens`, `mask` (default `true`).
2. **Run Claude:** `.venv/Scripts/python -m pairwise run`
   - Claude answers each new task by navigating the chart with read-only EHR tools.
   - The output is `runs/<task id>/model.json`: the answer plus the full tool trace.
   - Already-run tasks are skipped unless you pass `--force`.
3. **Write your improved response** in `runs/<task id>/ideal.md`.
4. **Check progress:** `.venv/Scripts/python -m pairwise status`
5. **Build the page:** `.venv/Scripts/python -m pairwise build`
   - This writes `site/index.html`, and updates `key.json`, which records which response is Claude's.
   - **Never share `key.json`.**
   - Watch for warnings about responses that could reveal their source.
6. **Publish:** ask Claude Code to publish `site/index.html` as the rating artifact.
   - Rebuild and republish to the same link whenever you add tasks; ratings are kept.
   - Share the link with raters at **Contributor** access, not Editor, because editors can read every rater's ratings.
7. **Export:** ask Claude Code to export the ratings, which saves `runs/_ratings.json`. Then run `.venv/Scripts/python -m pairwise export`.
   - This writes `results.csv` and `results.jsonl`.
   - `signed_pref` runs from −4 (strongly prefers Claude) to +4 (strongly prefers the human response).

## What raters see

The chart and both responses, with assessment and plan sections removed and the coded problem list replaced by the documented history. This is the same view Claude had. Responses appear as "Response 1/2" in a fixed random order per task. Raters never see the tool trace.

## Tests

`.venv/Scripts/python -m pytest` (unit tests). `PAIRWISE_LIVE=1 .venv/Scripts/python -m pytest tests/test_live.py` (needs the simulator, plus an API key for the agent test).
````

- [ ] **Step 5: Run the full suite**

Run: `.venv/Scripts/python -m pytest -q`
Expected: all unit tests pass; the live tests are skipped.

- [ ] **Step 6: Commit (controller)**

```bash
git add tests/test_live.py README.md tasks/example.yaml && git commit -m "docs: README, example task, live smoke tests"
```

---

### After implementation (controller, not a subagent)

1. Run `pairwise run --task ruq-pain-history` for one real task (needs the API key), write a placeholder `ideal.md` only if the user asks for a demo, then `pairwise build`.
2. Publish `site/index.html` with the Artifact tool. Declare these capabilities:
   `{db: {rules: [{path: "ratings", read: "admin", write: "owner"}, {path: "ratings/{self}", read: "interact", write: "interact"}]}, user: {}}`
3. Verify per the artifact-capabilities skill: run one `ArtifactData` `list` of `ratings`, then the same read at a lower `as_level`, to confirm a viewer can't see other raters' documents.
