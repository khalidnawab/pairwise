# Pairwise EHR rating

Blinded pairwise comparisons of Claude's answers about synthetic patients against your own improved answers, rated by clinical experts on an EHR-style page.

## Setup (once)

```bash
python -m venv .venv && .venv/Scripts/python -m pip install -e ".[dev]"
cd synthetic_hospital && docker compose up -d && cd ..   # EHR simulator on http://localhost:8000
export ANTHROPIC_API_KEY=...                               # or `ant auth login`
```

In PowerShell, set the key with `$env:ANTHROPIC_API_KEY="..."` instead of `export`.

Or put it in a `.env` file at the project root (git-ignored), one `NAME=value` per line, e.g. `ANTHROPIC_API_KEY=sk-ant-...`. The CLI loads it on start; a variable already set in your shell wins.

## Studio: the easy way to author tasks

```
.venv/Scripts/python -m pairwise studio
```

This opens http://127.0.0.1:8765 in your browser. The simulator must be running. Ctrl+C stops it.

- **Patients** (left): all 1,268 patients with age, sex, chronic history and the latest chief complaint. Search covers complaints and history.
- **Chart** (middle): encounters with full notes, problems, medications and results, exactly as the model and the raters see them.
  - Tick **Show what's hidden from the model** to also see the assessment/plan sections and coded diagnoses, shaded purple. Only you see these; runs and the rating page are always masked.
- **Prompt** (right): write a prompt for the open patient, then **Save & run**. The task goes into `tasks/studio.yaml` and the model's chart lookups appear live.
- **Your response:** **Start from model answer** copies the model's text into the editor. Edit it, use Preview to check the formatting, then **Save response** to write `ideal.md`. The page warns about wording that could reveal which answer is the model's.
- **Tasks** tab: every task and its state (not run, needs your response, ready, needs re-run). Tasks from other YAML files can be run, but their prompts are edited in their own file.
- **Build rating page** runs `pairwise build`; **Preview rating page** opens the result.

The studio listens only on this computer and refuses requests from other websites. The command-line steps below do the same things.

## Workflow

1. **Write tasks** in `tasks/*.yaml` (see `tasks/example.yaml`).
   - Optional per-task fields: `model`, `effort` (`low` to `max`), `max_tokens`, `mask` (default `true`).
   - For prompts asked at a particular visit: `encounter_date: 2025-01-15` tells Claude which encounter is "today", and `hide: [{encounter_id: 8693, section: imaging}]` keeps a section of that visit from Claude (for example the imaging it is asked to order). `section: diagnoses` instead removes the diagnoses first coded at that visit from the problem list, which matters with `mask: false`: the coded diagnosis of a visit is the dataset's answer for it, and a real chart would not list it yet. Pick a visit that is the patient's last; Claude can see every encounter in the chart, including later ones.
   - **Separate workspace:** set `PAIRWISE_ROOT` to a folder inside the repo (such as `workspaces/eval-p01-p12`) to keep its own `tasks/`, `runs/`, `site/` and `key.json`. It reads the repo's dataset and `.env`. PowerShell: `$env:PAIRWISE_ROOT="workspaces/eval-p01-p12"; .venv/Scripts/python -m pairwise studio --port 8766`.
2. **Run Claude:** `.venv/Scripts/python -m pairwise run`
   - Claude answers each new task by navigating the chart with read-only EHR tools.
   - The output is `runs/<task id>/model.json`: the answer plus the full tool trace.
   - Already-run tasks are skipped unless you pass `--force`.
   - Other flags: `--task <id>` (repeatable), `--model`, `--effort`, `--max-tokens`, `--no-fallbacks`.
   - **Rules variant:** `--rules rules/clinical_response_rules.md` appends the file to the system prompt and saves the answer as `runs/<task id>/variant-<name>.json` (name from `--variant`, or the file name). `model.json` is never touched, and the studio shows each variant next to the baseline.
   - **Standalone pages:** `.venv/Scripts/python -m pairwise cases --out <folder>` writes one read-only HTML page per task (chart as the model saw it, prompt, answer). Add `--variant rules` to show the rules answer instead, or `--with-variants` to show both.
   - It stops with exit code 4 if no Anthropic credentials are found (`ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_PROFILE`, or a saved `ant auth login`).
3. **Write your improved response** in `runs/<task id>/ideal.md`.
   - A BOM, CRLF line endings, trailing spaces and surrounding blank lines are normalised away, the same way for both responses.
4. **Check progress:** `.venv/Scripts/python -m pairwise status`
   - Notes flag truncated answers and answers given by a fallback model.
   - A task whose prompt, patient or `mask` setting changed since its model run shows as changed; re-run it with `run --task <id> --force`.
5. **Build the page:** `.venv/Scripts/python -m pairwise build`
   - This writes `key.json`, which records which response is Claude's, and then `site/index.html`.
   - It fetches each masked chart from the running simulator and caches it in `runs/_charts` (`--refresh-charts` refetches).
   - Tasks whose prompt, patient or `mask` setting changed since the model run are skipped until re-run.
   - **Never share `key.json`.** It holds a secret salt that decides each new task's response order; once a task is in the key, its order stays the same on every rebuild.
   - Watch for warnings. They flag responses that could reveal their source (self-identification, tool or ID names such as `section_id` or `encounter 12345`), truncated answers, and answers given by a fallback model. Edit or re-run before publishing.
6. **Publish:** ask Claude Code to publish `site/index.html` as the rating artifact.
   - Claude Code must declare these capabilities when publishing:

     ```json
     {"db": {"rules": [{"path": "ratings", "read": "admin", "write": "owner"},
                       {"path": "ratings/{self}", "read": "interact", "write": "interact"}]},
      "user": {}}
     ```

     Each rater can then read and write only their own `ratings/<rater id>` document, and only you can list them all.
   - After publishing, ask Claude Code to verify the rules: one ArtifactData `list` of `ratings`, plus the same read at a lower `as_level` (which must be refused).
   - Rebuild and republish to the same link whenever you add tasks; ratings are kept.
   - Share the link with raters at **Contributor** access, not Viewer or Editor. Viewers cannot save ratings, and editors can read every rater's ratings.
7. **Export:** ask Claude Code to export the ratings, which saves `runs/_ratings.json` in this shape:

   ```json
   {"documents": [{"id": "<rater id>", "data": {"tasks": {"<task id>": {"version": "...", "preference": 1, "scores": {}, "danger": {}, "comments": {}}}}}]}
   ```

   Then run `.venv/Scripts/python -m pairwise export`.
   - This writes `results.csv` and `results.jsonl`.
   - Optional: `runs/_raters.json` is a `{"<rater id>": "<name>"}` map that fills the `rater_name` column. Flags: `--ratings`, `--names`, `--out`.
   - Ratings on a task that is no longer on the page (skipped or removed in a later build) still export, unblinded with the last version recorded in `key.json`.

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | OK |
| 1 | Some tasks failed (`run`), or nothing was ready to build (`build`) |
| 2 | Bad input: a bad task file, unknown task ID, missing or malformed JSON (`model.json`, `key.json`, ratings) |
| 3 | Simulator problem: it can't be reached, or a chart could not be fetched |
| 4 | Missing Anthropic credentials (`run`) |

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

The chart and both responses, with assessment and plan sections removed and the coded problem list replaced by the documented history. This is the same view Claude had, except that sections a task `hide`s from Claude are still shown to raters. The chart narrative (HPI, past medical history) can still name earlier diagnoses; that is genuine documented history, the same as the simulator's own masked view, not a leak. Responses appear as "Response 1/2" in a fixed random order per task. Raters never see the tool trace.

## Tests

`.venv/Scripts/python -m pytest` (unit tests). `PAIRWISE_LIVE=1 .venv/Scripts/python -m pytest tests/test_live.py` (needs the simulator, plus an API key for the agent test).

In PowerShell: `$env:PAIRWISE_LIVE="1"; .venv/Scripts/python -m pytest tests/test_live.py`.
