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
   - Other flags: `--task <id>` (repeatable), `--model`, `--effort`, `--max-tokens`, `--no-fallbacks`.
3. **Write your improved response** in `runs/<task id>/ideal.md`.
4. **Check progress:** `.venv/Scripts/python -m pairwise status`
   - Notes flag truncated answers and answers given by a fallback model.
5. **Build the page:** `.venv/Scripts/python -m pairwise build`
   - This writes `site/index.html`, and updates `key.json`, which records which response is Claude's.
   - It fetches each masked chart from the running simulator and caches it in `runs/_charts` (`--refresh-charts` refetches).
   - **Never share `key.json`.**
   - Watch for warnings about responses that could reveal their source.
6. **Publish:** ask Claude Code to publish `site/index.html` as the rating artifact.
   - Rebuild and republish to the same link whenever you add tasks; ratings are kept.
   - Share the link with raters at **Contributor** access, not Viewer or Editor. Viewers cannot save ratings, and editors can read every rater's ratings.
7. **Export:** ask Claude Code to export the ratings, which saves `runs/_ratings.json`. Then run `.venv/Scripts/python -m pairwise export`.
   - This writes `results.csv` and `results.jsonl`.
   - Optional: `runs/_raters.json` maps rater IDs to names. Flags: `--ratings`, `--names`, `--out`.

## What raters give

Per task, each rater picks a preference on an 8-point scale (strong preference for Response 1 down to strong preference for Response 2), scores each response 1-5 on four dimensions (accuracy, completeness, safety, concision & usefulness), may flag a response as dangerous with a note, and may leave comments.

## Results columns

- `preference_raw` is the 1-8 value as given; `preferred_response` is 1 or 2.
- `signed_pref` runs from -4 (strongly prefers Claude) to +4 (strongly prefers the human response). `prefers_human` and `human_pref_strength` (1-4) are derived from it.
- `model_*` and `human_*` columns (accuracy, completeness, safety, usefulness, danger, danger note, comment) are mapped back from the blinded slots using `key.json`. The raw `r1_*` and `r2_*` columns keep the scores as the rater entered them for Response 1 and 2.
- `version_status` says how the rating relates to the current build:
  - `current`: rated the latest version of the task.
  - `stale`: rated an earlier version (the prompt, Claude's answer or `ideal.md` has since changed).
  - `unknown`: the task or version is not in `key.json`, so model and human columns stay empty.
  - `invalid`: the preference is missing or not an integer from 1 to 8, so model and human columns stay empty.
- `results.jsonl` has the same rows plus the raw `rating` record as submitted.

## What raters see

The chart and both responses, with assessment and plan sections removed and the coded problem list replaced by the documented history. This is the same view Claude had. Responses appear as "Response 1/2" in a fixed random order per task. Raters never see the tool trace.

## Tests

`.venv/Scripts/python -m pytest` (unit tests). `PAIRWISE_LIVE=1 .venv/Scripts/python -m pytest tests/test_live.py` (needs the simulator, plus an API key for the agent test).
