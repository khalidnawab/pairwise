from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from pathlib import Path

import yaml

ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
OPTIONAL_FIELDS = {"model", "max_tokens", "effort", "mask", "encounter_date", "hide"}
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SECTION_RE = re.compile(r"^[a-z_]+$")
ALLOWED_FIELDS = {"id", "prompt", "patient_id", "patient_ids"} | OPTIONAL_FIELDS
# Task ids become directory names under runs/; Windows cannot create these.
RESERVED_IDS = frozenset({"con", "prn", "aux", "nul", *(f"com{n}" for n in range(1, 10)),
                          *(f"lpt{n}" for n in range(1, 10))})


def is_reserved_id(task_id: str) -> bool:
    return task_id.lower() in RESERVED_IDS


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
    # The visit the prompt is asked "at"; the model is told this date as today's encounter.
    encounter_date: str | None = None
    # (encounter_id, section_type) pairs the model must not see, e.g. the imaging it is asked to order.
    hide: tuple[tuple[int, str], ...] = ()

    def to_dict(self) -> dict:
        d = asdict(self)
        d["hide"] = [list(h) for h in self.hide]
        return d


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
    if "encounter_date" in entry:
        v = entry["encounter_date"]
        v = v.isoformat() if hasattr(v, "isoformat") else v  # YAML reads a bare date as a date object
        if not isinstance(v, str) or not DATE_RE.match(v):
            raise _err(file, i, "encounter_date must be a date like 2025-01-15")
        out["encounter_date"] = v
    if "hide" in entry:
        v = entry["hide"]
        if not isinstance(v, list):
            raise _err(file, i, "hide must be a list of {encounter_id, section} entries")
        hide = []
        for h in v:
            eid = h.get("encounter_id") if isinstance(h, dict) else None
            sec = h.get("section") if isinstance(h, dict) else None
            if (not isinstance(h, dict) or set(h) != {"encounter_id", "section"} or isinstance(eid, bool)
                    or not isinstance(eid, int) or eid < 1 or not isinstance(sec, str) or not SECTION_RE.match(sec)):
                raise _err(file, i, "each hide entry must be {encounter_id: <positive integer>, section: <section type>}")
            hide.append((eid, sec))
        out["hide"] = tuple(hide)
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
    if is_reserved_id(task_id):
        raise _err(file, i, f"id {task_id!r} is a reserved device name on Windows; choose another id")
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


def task_files(tasks_dir: Path) -> list[Path]:
    tasks_dir = Path(tasks_dir)
    if not tasks_dir.exists():
        return []
    return sorted([*tasks_dir.glob("*.yaml"), *tasks_dir.glob("*.yml")], key=lambda p: p.name)


def load_task_file(file: Path) -> list[tuple[int, Task]]:
    """(entry index, task) pairs of one file; ids are unique-checked across files by load_tasks."""
    try:
        data = yaml.safe_load(file.read_text(encoding="utf-8")) or []
    except yaml.YAMLError as e:
        raise TaskError(f"{file.name}: invalid YAML: {e}") from e
    if not isinstance(data, list):
        raise TaskError(f"{file.name}: top level must be a list of tasks")
    return [(i, task) for i, entry in enumerate(data) for task in _expand(entry, file, i)]


def load_tasks(tasks_dir: Path) -> list[Task]:
    tasks: list[Task] = []
    seen: dict[str, str] = {}
    for file in task_files(tasks_dir):
        for i, task in load_task_file(file):
            if task.id in seen:
                raise TaskError(f"{file.name} entry {i + 1}: duplicate task id {task.id!r} (also in {seen[task.id]})")
            seen[task.id] = file.name
            tasks.append(task)
    return tasks
