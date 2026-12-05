# Pairwise EHR Rating: Design

Date: 2026-12-04
Status: approved in brainstorming; implementation next

## Goal

Create pairwise comparison tasks over synthetic patient charts. Each task is a prompt about one patient. Claude answers it by navigating a simulated EHR with tools (response from the model). The project owner supplies an improved response (the human response). Clinical experts compare the two, blinded, on a shared web page that looks like an EHR, and record structured ratings plus free-text feedback.

## Data source

Synthetic Hospital v1.3 (arXiv 2609.30027), cloned at `D:\projects\pairwise\synthetic_hospital` (its own git repo, git-ignored here). Fully synthetic: 1,268 patients, 5,602 encounters. Its simulator (FastAPI, Postgres, Redis) runs with `docker compose up -d` in that folder and serves `http://localhost:8000`.

## Layout

```
D:\projects\pairwise\
  synthetic_hospital\     cloned dataset and simulator (unchanged)
  pairwise\               Python package (our code)
  tests\                  pytest suite
  tasks\                  task definitions (YAML), written by the owner
  runs\<task_id>\         model.json (run output) and ideal.md (owner's response)
  runs\_charts\           cached masked charts, one JSON file per patient
  site\index.html         built rating page
  key.json                blinding key (local only, never published)
```

Git-ignored: `synthetic_hospital/`, `runs/`, `site/`, `key.json`, `.venv/`, `.superpowers/`, exports.

## Components

### 1. Task definitions (`tasks/*.yaml`)

A single task:

```yaml
- id: ruq-pain-history-1679
  patient_id: 1679
  prompt: "She's back in the ED with RUQ pain. What in her history matters for the workup?"
```

A template entry expands into one task per patient. Each generated ID is `<id>-<patient_id>`, and `{patient_id}` may appear in the prompt:

```yaml
- id: previsit-summary
  patient_ids: [1679, 1680, 1702]
  prompt: "Write a pre-visit summary for this patient's next appointment."
```

Optional per-task fields: `model`, `max_tokens`, `effort`, `mask` (default `true`). Task IDs must be unique across all files, and match `^[a-z0-9][a-z0-9-]*$`. A file that breaks a rule is rejected with an error that names the file and the entry.

### 2. EHR client and masking (`pairwise/ehr.py`, `pairwise/masking.py`)

- **Authentication.** The client signs in to the simulator with OAuth2 as a user with the `attending` role, which has full section access. It registers that user first if it doesn't exist.
- **Tool calls.** Tools are executed through `POST /agent/tools`.
- **Read-only tools exposed to the model:** `search_patients`, `open_chart`, `view_encounters`, `view_encounter_detail`, `view_section`, `view_results`, `view_medications`, `view_problem_list`, `search_chart`. Their schemas are taken from `GET /agent/tools`, filtered to this list, and converted to Anthropic tool format.
- **Masking.** One function, `mask(tool_name, result, chart_problems)`, applies two rules, the same ones the simulator's `/env` endpoints use (see `epic_sim/app/services/env_service.py`):
  1. Recursively drop note sections whose type is `assessment` or `plan`.
  2. For `view_problem_list`, and for the `active_problems` field of `open_chart`, return the patient's documented chronic conditions instead of the graph-derived diagnoses. Those diagnoses are the benchmark's reference answers, and they leak the current visit's diagnosis.

  `chart_problems` comes from the patient's `profile.chronic_conditions` in `benchmark_v1.3.db`, read-only, shaped as `env_service._load_context` shapes it. Masking is on by default; `mask: false` on a task turns it off.

### 3. Agent runner (`pairwise/runner.py`, CLI `pairwise run`)

- **Model.** Uses the Anthropic Python SDK. Default model `claude-opus-5-5`; model, max tokens and effort can be set per run or per task. Requires `ANTHROPIC_API_KEY`.
- **Prompts.** The system prompt casts the model as a clinician's assistant working inside the hospital EHR. The patient's ID is stated up front, and the model is told to base its answer on the chart. The user message is the task prompt.
- **Loop.** A standard tool-use loop: each tool call is executed through the EHR client, masked, and returned as a tool result. The loop ends when the model replies without calling a tool. The budget is 40 tool calls; at the budget, one final turn is sent with tools disabled, asking for the answer.
- **Errors.**
  - A tool error from the simulator goes back to the model as an `is_error` tool result.
  - The simulator being unreachable aborts the run with a clear message.
  - Anthropic API errors use the SDK's retries. After that, the task is marked failed in `runs/<id>/error.json` and the remaining tasks continue.
- **Output.** `runs/<id>/model.json` contains:
  - the task and the resolved settings
  - the final response text
  - the full trace: each turn's tool calls with arguments, the masked results and the duration in ms
  - token usage, and start and end timestamps
- **Re-runs.** An existing `model.json` is never overwritten unless `--force` is passed.
- **Selection.** `pairwise run [--task ID ...]`; with no selection, it runs all tasks that don't have a run yet.

### 4. Owner's response

The owner writes `runs/<id>/ideal.md` as Markdown. The pipeline only reads it. `pairwise status` lists every task with its state: no run, run failed, awaiting the owner's response, ready to build.

### 5. Build (`pairwise/build.py`, CLI `pairwise build`)

- **Which tasks.** Builds only tasks that have both `model.json` and `ideal.md`.
- **Chart data.** Fetched through the same masked tools, so raters see what the model could see:
  - `open_chart`
  - `view_encounters`
  - `view_encounter_detail` for every encounter
  - `view_results`
  - `view_medications`
  - the masked problem list

  It's cached in `runs/_charts/<patient_id>.json`; `--refresh-charts` re-fetches.
- **Order.** The first time a task is built, Response 1 or 2 is chosen with a random generator seeded with the task ID and a secret salt stored in `key.json`, so the order can't be recomputed from the page. Later builds reuse the task's most recent slot from `key.json`, so the order is stable across rebuilds and new versions.
- **Normalisation.** Both responses go through the same normalisation before versioning: a leading BOM is dropped, line endings become LF, trailing whitespace is stripped from every line, and surrounding blank lines are removed. Formatting can't tell them apart.
- **Task version.** The first 12 hex characters of the SHA-256 of the prompt, the model response and the owner's response.
- **Key.** `key.json` is `{salt: <hex>, tasks: {<task id>: {latest: <version>, versions: {<version>: {model_slot: 1|2, model, served_by}}}}}`. Older versions are kept, so ratings of an earlier version can still be unblinded. It is never published.
- **Page payload.** Per task: ID, version, patient ID, prompt, `response_1`, `response_2`, plus the charts, deduplicated by patient. It contains no slot labels, model names, trace or key data.
- **Self-identification warning.** Build warns, without failing, when a response contains phrases that could reveal its source (for example "as an AI", "Claude", "language model"), so the owner can edit before publishing.
- **Output.** `site/index.html`: a single self-contained file, built from the template in `pairwise/page/` with the payload inlined as JSON.

### 6. Rating page (`pairwise/page/`)

Layout A (side by side), styled like an EHR, with light and dark themes. Works at phone width by stacking.

- **Patient header:** patient ID, age, sex, insurance, allergies.
- **Queue strip:** "Task n of N", previous and next buttons, and a jump list marking each task as rated or not by the current viewer.
- **Left side, the chart:**
  - Tabs: Encounters (newest first; expand to the full note, section by section), Problems, Medications, Results (labs, imaging, pathology).
  - A text search over the chart that highlights matching sections.
- **Right side, the task:** the prompt; Response 1 and Response 2 side by side, rendered from Markdown with all text escaped (no raw HTML); then the rating form.
- **Rating form:**
  - **Preference** on an 8-point forced choice, `1 2 3 4 | 5 6 7 8`. 1 to 4 favor Response 1 and 5 to 8 favor Response 2; the further from the center, the stronger the preference. Required.
  - **Per response, 1 to 5:** four scores: clinical accuracy, completeness, safety, and concision and usefulness (one combined score, not two). All four are required for each response.
  - **Per response:** a dangerous-error flag. If the flag is set, a note is required.
  - **Free text:** a comment on Response 1, on Response 2, and overall. Optional.
- **Saving.** Submit is enabled only when the required fields are filled in. A rater can reopen and change a submitted rating. Unsent drafts are kept in the browser's localStorage, with all access in try/catch.
- **Without database access** (signed out, or no grant), the page still renders the chart and the tasks, and the form says ratings can't be saved.
- **Escaping.** All values from the payload or the database are set with textContent or escaped.

### 7. Ratings storage (artifact `db` capability)

- The page is published as one Claude artifact. It declares the `db` and `user` capabilities. Republishing updates the same URL, and ratings persist in the database.
- **Record:** one document per rater at `ratings/<user id>`: `{rater, updated_at, tasks: {<task id>: {version, preference, scores, danger, comments, submitted_at}}}`. Each save writes the whole document with `set`.
- **Access rules:** `[{path: "ratings", read: "admin", write: "owner"}, {path: "ratings/{self}", read: "interact", write: "interact"}]`. Each Contributor reads and writes only their own document; the owner and editors read all of them; only the owner can change someone else's.
- **Sharing:** raters must hold **Contributor** access. Viewers and outside guests (who hold `view`) can't write, and editors could read every rater's ratings. The publish hand-off message says this.

### 8. Export (`pairwise/export.py`, CLI `pairwise export`)

Input is a JSON dump of the ratings collection. Claude produces it with `ArtifactData` `list` on request and saves it to `runs/_ratings.json`. The export joins each rating with `key.json` on task ID and version; a rating on an older version is unblinded through that version's key entry and marked `stale`; an unknown version is marked `unknown`. A rating whose preference is missing or not an integer 1 to 8 is marked `invalid` (its unblinded fields stay empty) rather than aborting the export.

It writes `results.jsonl` (full records: each row plus a `rating` field holding the raw rating as stored) and `results.csv` (one row per rating) with:
- Rater name: resolved from the rater ID when Claude supplies a name map, otherwise the ID.
- The raw 1 to 8 preference, and `prefers_human` (bool).
- `human_pref_strength` from 1 to 4, where 1 is weakest and 4 is strongest, toward whichever side was preferred.
- `signed_pref`, from −4 (strongly prefers the model) to +4 (strongly prefers the human), with no 0. This is computed from the slot in `key.json`.
- The dimension scores mapped to `model_*` and `human_*`, the flags and notes, and the comments mapped to model or human.
- The raw per-response data, filled on every row including `unknown` and `invalid` ones: `r1_*` and `r2_*` scores, `r1_danger`, `r1_danger_note`, `r2_danger`, `r2_danger_note`, `comment_r1`, `comment_r2`.

### 9. Studio (`pairwise/studio.py`, `pairwise/page/studio.html`, CLI `pairwise studio`)

Added 2026-12-05: a local authoring app for the owner, so prompts can be written while looking at the chart.

- **Server:** a stdlib threaded HTTP server bound to 127.0.0.1 (default port 8765) with a small JSON API. No new dependencies.
  - It rejects requests whose Host isn't its own (against DNS rebinding).
  - Writes need an `X-Pairwise-Studio` header and a same-origin `Origin`, so other websites can't start paid runs or write files.
- **Patients:** read from `benchmark_v1.3.db`: age, sex, insurance, visit count, chronic conditions (as the model sees them) and chief complaints. Benchmark diagnoses are sent only in reveal mode.
- **Chart:** the same masked chart the build uses, from the same cache. Reveal mode also loads the unmasked chart and flags assessment/plan sections and coded diagnoses as hidden. Reveal is display-only: runs always use the task's `mask` setting, and the build always uses the masked cache.
- **Tasks:** created and edited only in `tasks/studio.yaml`, and validated together with every other task file before the change is kept. Tasks from other files are read-only in the studio but can be run.
- **Runs:** start in a background thread through `runner.run_tasks`, which now takes an `on_progress` callback. The page polls for live tool calls. Replacing an existing run needs explicit confirmation.
- **Owner's response:** edited in the page and saved as `runs/<id>/ideal.md`, with LF line endings. The page shows the build's self-identification warnings.
- **Build:** a button runs `build_site`, and `/preview` serves `site/index.html`.

## Blinding requirements

- The published page holds no key data, slot labels, model names or traces.
- The order is random per task and stable across rebuilds.
- Raters can't read other raters' ratings.

## Testing

- **Unit tests:** task loading and template expansion (including duplicate and invalid IDs), masking (assessment and plan removed at any depth, problem list replaced in both tools, other content untouched, `mask: false` passes the result through), Anthropic tool schema conversion, the runner loop with a fake model client and a fake EHR client (normal finish, tool error, budget hit, skip-if-exists), ordering determinism, version hashing, building the payload, and the export mapping (all 8 preference values for both slots).
- **Blinding test:** a built `site/index.html` contains no `key.json` values and no model ID, and no payload field name or UI label contains "model", "human", "ideal", "claude" or "trace". Response text is excluded from this check, because it may use those words naturally.
- **Live smoke test** (marked, skipped unless the simulator is up and an API key is set): one real task end to end.
- **After the first publish:** one `ArtifactData` list of the ratings collection, and a read at a lower `as_level` confirming a viewer can't see another rater's records.

## Out of scope

- Showing the trace to raters
- Several models per task
- Agreement statistics between raters
- The write tools (orders, problems, pre-reads)
