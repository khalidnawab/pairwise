from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from .build import read_ideal, run_mismatch
from .config import REPO_ROOT, Paths, default_paths, is_repo_workspace, load_dotenv, sim_url
from .io import read_json
from .tasks import EFFORTS, Task, TaskError, load_tasks

# Exit codes: 0 ok, 1 failures or nothing built, 2 bad input, 3 simulator problem, 4 missing credentials.
BAD_INPUT_ERRORS = (FileNotFoundError, KeyError, json.JSONDecodeError, TaskError)


def _bad_input(e: Exception) -> int:
    msg = f"missing field {e}" if isinstance(e, KeyError) else str(e)
    print(f"error: {type(e).__name__}: {msg}".replace("\n", " "), file=sys.stderr)
    return 2


def task_state(paths: Paths, task: Task) -> tuple[str, list[str]]:
    d = paths.runs_dir / task.id
    if not (d / "model.json").exists():
        return ("run failed (see error.json)" if (d / "error.json").exists() else "no run"), []
    rec = read_json(d / "model.json")
    notes = [n for n, on in (("answer truncated", rec.get("truncated")),
                             ("fallback model answered", rec.get("fallback_used"))) if on]
    mismatch = run_mismatch(task, rec)
    if mismatch:
        return mismatch, notes
    if not (d / "ideal.md").exists() or not read_ideal(d / "ideal.md"):
        return "needs ideal.md", notes
    return "ready", notes


def cmd_status(paths: Paths, tasks) -> int:
    if not tasks:
        print(f"No tasks yet. Add YAML files to {paths.tasks_dir}.")
        return 0
    width = max(len(t.id) for t in tasks)
    ready = 0
    for t in tasks:
        state, notes = task_state(paths, t)
        ready += state == "ready"
        print(f"{t.id:<{width}}  patient {t.patient_id:<6}  {state}" + (f"  [{'; '.join(notes)}]" if notes else ""))
    print(f"\n{ready} of {len(tasks)} ready to build.")
    return 0


def cmd_run(paths: Paths, tasks, args) -> int:
    import anthropic

    from .ehr import EHRClient, EHRUnavailable
    from . import runner

    if args.task:
        by_id = {t.id: t for t in tasks}
        unknown = [i for i in args.task if i not in by_id]
        if unknown:
            print(f"error: unknown task id(s): {', '.join(unknown)}", file=sys.stderr)
            return 2
        selected = [by_id[i] for i in args.task]
    else:
        selected = tasks
    if not runner.has_credentials():
        print(f"error: {runner.CREDENTIALS_MESSAGE}", file=sys.stderr)
        return 4
    rules = variant = None
    if args.rules:
        try:
            rules = args.rules.read_text(encoding="utf-8-sig")
        except OSError as e:
            print(f"error: can't read {args.rules}: {e}", file=sys.stderr)
            return 2
        variant = args.variant or re.sub(r"[^a-z0-9]+", "-", args.rules.stem.lower()).strip("-") or "rules"
    elif args.variant:
        print("error: --variant needs --rules", file=sys.stderr)
        return 2
    overrides = {"model": args.model, "effort": args.effort, "max_tokens": args.max_tokens,
                 "fallbacks": False if args.no_fallbacks else None}
    try:
        summary = runner.run_tasks(selected, runs_dir=paths.runs_dir, ehr=EHRClient(sim_url()), client=anthropic.Anthropic(),
                            db_path=paths.sim_db, overrides=overrides, force=args.force,
                            rules=rules, variant=variant)
    except EHRUnavailable as e:
        print(f"error: {e}", file=sys.stderr)
        return 3
    except runner.MissingCredentials as e:
        print(f"error: {e}", file=sys.stderr)
        return 4
    print(f"\nran {len(summary['ran'])}, skipped {len(summary['skipped'])}, failed {len(summary['failed'])}")
    return 1 if summary["failed"] else 0


def cmd_build(paths: Paths, tasks, args) -> int:
    from .build import build_site
    from .ehr import EHRClient, EHRToolError, EHRUnavailable

    try:
        result = build_site(paths, tasks, EHRClient(sim_url()), refresh_charts=args.refresh_charts)
    except (EHRUnavailable, EHRToolError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 3
    except BAD_INPUT_ERRORS as e:
        return _bad_input(e)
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
    try:
        names = read_json(names_path) if names_path.exists() else {}
        rows = rows_from(load_rating_docs(ratings), read_json(paths.key_path), names)
    except BAD_INPUT_ERRORS as e:
        return _bad_input(e)
    csv_path, jsonl_path = write_results(rows, args.out or paths.root)
    stale = sum(r["version_status"] != "current" for r in rows)
    print(f"Wrote {len(rows)} rating(s) to {csv_path} and {jsonl_path}" + (f" ({stale} not on the current version)" if stale else ""))
    return 0


def cmd_cases(paths: Paths, tasks, args) -> int:
    from .cases import write_cases
    from .ehr import EHRClient, EHRToolError, EHRUnavailable

    out = args.out or paths.root / "cases"
    try:
        written, skipped = write_cases(paths, tasks, EHRClient(sim_url()), out, with_variants=args.with_variants, variant=args.variant)
    except (EHRUnavailable, EHRToolError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 3
    except BAD_INPUT_ERRORS as e:
        return _bad_input(e)
    for task_id, reason in skipped:
        print(f"skipped {task_id}: {reason}")
    print(f"Wrote {len(written)} case page(s) to {out}")
    return 0 if written else 1


def cmd_studio(paths: Paths, args) -> int:
    import webbrowser

    import anthropic

    from . import runner
    from .ehr import EHRClient
    from .studio import Studio, make_server

    studio = Studio(paths, ehr_factory=lambda: EHRClient(sim_url()), client_factory=anthropic.Anthropic,
                    has_credentials=runner.has_credentials)
    try:
        server = make_server(studio, port=args.port)
    except OSError as e:
        print(f"error: can't listen on port {args.port} ({e}). Try --port with another number.", file=sys.stderr)
        return 2
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"Pairwise Studio is running at {url}  (Ctrl+C to stop)")
    if not runner.has_credentials():
        print(f"note: {runner.CREDENTIALS_MESSAGE} You can browse charts, but runs will fail until you do.")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
    return 0


def _positive_int(value: str) -> int:
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"must be a positive integer, got {value!r}")
    if n < 1:
        raise argparse.ArgumentTypeError(f"must be a positive integer, got {value!r}")
    return n


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pairwise", description="Pairwise comparison tasks over the Synthetic Hospital EHR.",
        epilog="Exit codes: 0 ok, 1 failures or nothing built, 2 bad input, 3 simulator problem, "
               "4 missing Anthropic credentials.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="show every task and what it still needs")
    run = sub.add_parser("run", help="run Claude on tasks that have no run yet")
    run.add_argument("--task", action="append", help="task id (repeatable); default: all")
    run.add_argument("--force", action="store_true", help="re-run tasks that already have a run")
    run.add_argument("--model", help="model id, overriding the task file (default: the task's model, else claude-opus-5-5)")
    run.add_argument("--effort", choices=EFFORTS, help="effort level, overriding the task file")
    run.add_argument("--max-tokens", type=_positive_int, help="output token limit per request (positive integer)")
    run.add_argument("--rules", type=Path, help="text file appended to the system prompt; the answer is saved as a variant "
                     "next to model.json, which is left unchanged")
    run.add_argument("--variant", help="variant name for --rules (default: from the file name)")
    run.add_argument("--no-fallbacks", action="store_true", help="don't let another model answer if this one refuses")
    build = sub.add_parser("build", help="build site/index.html from ready tasks")
    build.add_argument("--refresh-charts", action="store_true", help="refetch cached charts from the simulator")
    studio = sub.add_parser("studio", help="open the authoring app in your browser (charts, prompts, runs, your responses)")
    studio.add_argument("--port", type=int, default=8765, help="local port (default 8765)")
    studio.add_argument("--no-browser", action="store_true", help="don't open a browser window")
    cases = sub.add_parser("cases", help="write one standalone HTML page per run task (chart as the model saw it, prompt, answer)")
    cases.add_argument("--out", type=Path, help="output folder (default: cases/ in the project root)")
    cases.add_argument("--with-variants", action="store_true", help="also show each variant answer (runs made with --rules)")
    cases.add_argument("--variant", help="show only this variant's answer (e.g. rules) instead of the baseline")
    export = sub.add_parser("export", help="join exported ratings with key.json")
    export.add_argument("--ratings", type=Path, help="exported ratings JSON (default: runs/_ratings.json)")
    export.add_argument("--names", type=Path, help="rater id -> name JSON map (default: runs/_raters.json, optional)")
    export.add_argument("--out", type=Path, help="folder for results.csv and results.jsonl (default: project root)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    paths = default_paths()
    load_dotenv(paths.root / ".env")
    if is_repo_workspace(paths.root):
        load_dotenv(REPO_ROOT / ".env")  # a workspace shares the repo's key; nothing already set is overridden
    if args.cmd == "export":
        return cmd_export(paths, args)
    if args.cmd == "studio":
        return cmd_studio(paths, args)
    try:
        tasks = load_tasks(paths.tasks_dir)
    except TaskError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if args.cmd == "status":
        try:
            return cmd_status(paths, tasks)
        except BAD_INPUT_ERRORS as e:
            return _bad_input(e)
    if args.cmd == "run":
        return cmd_run(paths, tasks, args)
    if args.cmd == "cases":
        return cmd_cases(paths, tasks, args)
    return cmd_build(paths, tasks, args)
