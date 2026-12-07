from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import anthropic

from .ehr import EHRToolError, EHRUnavailable, to_anthropic_tools
from .io import write_json
from .masking import DIAGNOSES, hide_diagnoses, hide_sections, load_chart_problems, load_new_diagnoses, mask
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

CREDENTIAL_ENV_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE")
CREDENTIALS_MESSAGE = ('no Anthropic credentials. Set ANTHROPIC_API_KEY (PowerShell: $env:ANTHROPIC_API_KEY="..."; '
                       'Git Bash: export ANTHROPIC_API_KEY=...) or run `ant auth login`.')


class MissingCredentials(RuntimeError):
    """No usable Anthropic credentials; every task in the batch would fail the same way."""


def _profile_on_disk() -> bool:
    """True if the SDK would find a saved login (from `ant auth login`) without any env var."""
    from anthropic.lib.credentials import default_credentials

    try:
        return default_credentials() is not None
    except Exception:  # a broken saved profile: let the SDK report it properly when the run starts
        return True


def has_credentials() -> bool:
    return any(os.environ.get(v) for v in CREDENTIAL_ENV_VARS) or _profile_on_disk()


def _is_auth_type_error(e: TypeError) -> bool:
    return "authentication" in str(e).lower()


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


def execute_tool(ehr, name: str, args: dict, chart_problems: list[dict], mask_enabled: bool,
                 hidden: set[tuple[int, str]] = frozenset(),
                 hidden_dx: set[int] = frozenset()) -> tuple[Any, bool]:
    try:
        raw = ehr.call(name, args)
    except EHRToolError as e:
        return {"error": str(e)}, True
    out = mask(name, raw, chart_problems) if mask_enabled else raw
    out = hide_sections(name, args, out, hidden)
    out = hide_diagnoses(name, out, hidden_dx)
    return out, isinstance(out, dict) and set(out) == {"error"}


def first_message(task: Task) -> str:
    head = f"Patient ID: {task.patient_id}"
    if task.encounter_date:
        head += f"\nToday's encounter: {task.encounter_date}"
    return f"{head}\n\n{task.prompt}"


def system_prompt(rules: str | None = None) -> str:
    """The base system prompt, with extra response rules appended when a variant run supplies them."""
    return SYSTEM_PROMPT + ("\n\n" + rules.strip() if rules and rules.strip() else "")


def variant_file(variant: str | None) -> str:
    return f"variant-{variant}.json" if variant else "model.json"


def _create(client, settings: RunSettings, messages: list, tools: list, final: bool, system: str = SYSTEM_PROMPT):
    kw: dict = dict(model=settings.model, max_tokens=settings.max_tokens, system=system,
                    messages=messages, tools=tools, output_config={"effort": settings.effort})
    if final:
        kw["tool_choice"] = {"type": "none"}
    if settings.fallbacks:
        return client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default", **kw)
    return client.messages.create(**kw)


def _fallback_ran(resp) -> bool:
    iterations = getattr(resp.usage, "iterations", None) or []
    return any(getattr(e, "type", None) == "fallback_message" for e in iterations)


def run_task(task: Task, *, ehr, client, chart_problems: list[dict], settings: RunSettings,
             hidden_dx: set[int] = frozenset(), rules: str | None = None, on_progress: Callable[[dict], None] | None = None) -> dict:
    """on_progress, if given, is called with small dicts as the run advances (for live displays)."""
    notify = on_progress or (lambda event: None)
    tools = to_anthropic_tools(ehr.tool_definitions())
    messages: list[dict] = [{"role": "user", "content": first_message(task)}]
    hidden = set(task.hide)
    system = system_prompt(rules)
    record: dict = {"schema": 1, "task": task.to_dict(), "settings": asdict(settings), "started_at": _now(),
                    "turns": [], "usage": {f: 0 for f in USAGE_FIELDS}}
    calls_used, final, fallback_used, served_by = 0, False, False, set()
    while True:
        try:
            resp = _create(client, settings, messages, tools, final, system)
        except anthropic.APIError as e:
            record.update(tool_calls_used=calls_used, budget_exhausted=final, served_by=sorted(served_by),
                          fallback_used=fallback_used, finished_at=_now(), error=f"{type(e).__name__}: {e}")
            raise RunFailed(f"API error: {type(e).__name__}: {e}", record) from e
        for f in USAGE_FIELDS:
            record["usage"][f] += getattr(resp.usage, f, 0) or 0
        served_by.add(resp.model)
        fallback_used = fallback_used or _fallback_ran(resp)
        turn = {"stop_reason": resp.stop_reason, "content": [_dump(b) for b in resp.content], "tool_calls": []}
        record["turns"].append(turn)
        notify({"kind": "turn", "n": len(record["turns"]), "stop_reason": resp.stop_reason})
        messages.append({"role": "assistant", "content": resp.content})
        if resp.stop_reason == "pause_turn":
            continue
        if resp.stop_reason != "tool_use" or final:
            break
        results: list[dict] = []
        for b in resp.content:
            if getattr(b, "type", None) != "tool_use":
                continue
            args = dict(b.input or {})
            t0 = time.perf_counter()
            if calls_used >= settings.tool_budget:
                out, is_error = {"error": "Tool budget exhausted."}, True
            else:
                calls_used += 1
                out, is_error = execute_tool(ehr, b.name, args, chart_problems, task.mask, hidden, hidden_dx)
            turn["tool_calls"].append({"id": b.id, "name": b.name, "input": args, "result": out,
                                       "is_error": is_error, "ms": round((time.perf_counter() - t0) * 1000)})
            notify({"kind": "tool", "n": calls_used, "name": b.name, "input": args, "is_error": is_error})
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
    if rules and rules.strip():
        record["rules"] = rules.strip()
    if last["stop_reason"] == "refusal":
        raise RunFailed("the model refused the request", record)
    if not text:
        raise RunFailed(f"the model returned no answer text (stop_reason={last['stop_reason']})", record)
    return record


def run_tasks(tasks: list[Task], *, runs_dir: Path, ehr, client, db_path: Path, overrides: dict | None = None,
              force: bool = False, log: Callable[[str], None] = print,
              on_progress: Callable[[dict], None] | None = None,
              rules: str | None = None, variant: str | None = None) -> dict:
    """With `variant`, the run is saved as runs/<task>/variant-<name>.json and model.json is left alone."""
    summary: dict[str, list[str]] = {"ran": [], "skipped": [], "failed": []}
    for task in tasks:
        task_dir = Path(runs_dir) / task.id
        out = task_dir / variant_file(variant)
        err_path = task_dir / ("error.json" if not variant else f"error-{variant}.json")
        if out.exists() and not force:
            summary["skipped"].append(task.id)
            log(f"skip    {task.id} (already run; use --force to redo)")
            continue
        settings = resolve_settings(task, overrides)
        log(f"run     {task.id} ({settings.model}, effort {settings.effort})" + (f" [variant {variant}]" if variant else ""))
        try:
            chart_problems = load_chart_problems(db_path, task.patient_id)
            hidden_dx = load_new_diagnoses(db_path, task.patient_id,
                                           {eid for eid, sec in task.hide if sec == DIAGNOSES})
            record = run_task(task, ehr=ehr, client=client, chart_problems=chart_problems, settings=settings,
                              hidden_dx=hidden_dx, rules=rules,
                              on_progress=on_progress)
        except EHRUnavailable:
            raise
        except TypeError as e:
            # The SDK raises a bare TypeError when it finds no credentials; that is fatal for the batch.
            if _is_auth_type_error(e):
                raise MissingCredentials(CREDENTIALS_MESSAGE) from e
            raise
        except (RunFailed, EHRToolError, KeyError, FileNotFoundError, anthropic.APIError) as e:
            write_json(err_path, {"task_id": task.id, "error": f"{type(e).__name__}: {e}",
                                                 "at": _now(), "record": getattr(e, "record", None)})
            summary["failed"].append(task.id)
            log(f"FAILED  {task.id}: {type(e).__name__}: {e}")
            continue
        if variant:
            record["variant"] = variant
        write_json(out, record)
        err_path.unlink(missing_ok=True)
        summary["ran"].append(task.id)
        notes = [n for n, on in (("fallback model answered", record["fallback_used"]),
                                 ("answer truncated", record["truncated"]),
                                 ("tool budget hit", record["budget_exhausted"])) if on]
        log(f"ok      {task.id}: {record['tool_calls_used']} tool calls" + (f" [{'; '.join(notes)}]" if notes else ""))
    return summary
