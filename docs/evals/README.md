# Extraction eval (JYR-24)

A 30-link set and a script that measures how well Tier 1 and Tier 2 extraction work with a given
model, so we can pick the smallest model that meets the targets. The harness is done. What is left
is collecting links, labelling them and running on the VM (see "Owner steps").

The script calls the real import flow (`run_import`) once per link, sequentially, with no retries
and no database. Only these things are replaced: the token budget (off), the draft cache (always a
miss) and the ingredient catalog (off unless `--catalog db`).

## Choose the links

Aim for 30 public links that people actually save:

- Platform mix: about 8 TikTok, 8 Instagram Reels, 8 YouTube (Shorts and full videos), 6 Facebook.
- 3 to 5 non-recipes (`is_recipe = false`): a vlog, a restaurant tour, an ad. They test rejection.
- Mix captioned recipes (ingredients in the caption) with uncaptioned ones (spoken only), so Tier 2
  gets exercised, and short clips with long videos.
- Skip recipe web pages: complete JSON-LD never reaches the model, so they say nothing about it.
  `platform = "web"` is allowed in the format if you want one anyway.
- Do not use private, age-gated or login-only videos.

## Hand-label the ingredients

For each recipe link, watch the video and list its ingredients in `ingredients`:

- One label per ingredient line, as a canonical singular noun phrase: `"tomato"`, `"chicken thigh"`.
- Drop quantities, units and prep words (`"2 cloves garlic, minced"` becomes `"garlic"`).
- Synonyms for one ingredient go in one label, separated by `|`: `"scallion|green onion"`.
- Add salt, pepper, oil or water only if the video lists them.
- Non-recipes get no labels.

Matching is forgiving. Strict matching runs first (a shared normalized name; plurals and case
are ignored). Then loose matching pairs the remaining labels with predictions by token subset: a
label matches a prediction when all the label's words, singularized, appear in the prediction
(`"chicken thigh"` matches `"boneless chicken thighs"`; `"oil"` would match `"olive oil"`, so make
labels as specific as the video is). One label matches one prediction; a repeated prediction counts
as a false positive. The headline F1 counts strict plus loose matches; strict F1 is shown beside it
so you can see how much the loose pass adds.

## From placeholder to verified

`links.toml` ships with 30 `placeholder` entries that never run. For each:

1. Replace `url` with the real link. The platform must match the host.
2. Write the `ingredients` labels and an optional `notes`.
3. Set `status = "candidate"` once the link is in, then `"verified"` when the labels are checked.
   A verified recipe needs at least one label.

Check the file any time:

```bash
cd apps/api
uv run python -m mise.evals.extraction validate
```

Only `verified` links run. `--include-candidates` also runs `candidate` links. Keep ids stable,
because results refer to them.

## Set up the VM

1. Install the API with the Tier 2 extras (`uv sync --frozen --extra whisper`) and `ffmpeg`.
2. Download the GGUF files for Qwen2.5 1.5B, 3B and 7B (instruct, Q4_K_M) into `models/`.
3. Run one `llama-server` at a time, with one slot, so timings are not shared:

   ```bash
   llama-server -m models/qwen2.5-3b-instruct-q4_k_m.gguf --port 8080 --parallel 1
   export LLM_BASE_URL=http://127.0.0.1:8080
   ```

   Stop it and start the next model for each run. Keep the same host and settings for all three.
4. Use a `--llm-timeout` large enough for the 7B model on CPU (the default is 180 s).

## Run

From `apps/api`, once per model (all with `--host-label vm`):

```bash
uv run python -m mise.evals.extraction run --label qwen2.5-1.5b-q4km --params-b 1.5 --host-label vm
uv run python -m mise.evals.extraction run --label qwen2.5-3b-q4km   --params-b 3   --host-label vm
uv run python -m mise.evals.extraction run --label qwen2.5-7b-q4km   --params-b 7   --host-label vm
uv run python -m mise.evals.extraction compare ../../docs/evals/results/*.json
```

Useful options: `--only tt-01,yt-03` (rerun some links), `--no-tier2` (Tier 1 only), `--delay 3`
(seconds between links, to stay polite to the platforms), `--no-warmup`, `--catalog db` (read-only
ingredient catalog; needs `DATABASE_URL`), `--plan-notes-runs 10`.

Each run writes `docs/evals/results/<date>-<label>.json` and `docs/evals/<date>-<label>.md`.
`report <result.json>` re-renders the Markdown. `compare` writes
`docs/evals/<date>-model-decision.md`. Existing files are never overwritten: a second run or
decision on the same day and label gets a `-2`, `-3` suffix.

Exit codes: `run` exits 0 even when targets are missed (2 for bad setup, such as no model server or
no runnable links). `compare` exits 0 when it picks a model (possibly provisional) and 3 when no
model meets the targets. `validate` exits 1 for an invalid dataset.

Interrupted runs: each finished link is appended to
`docs/evals/results/<date>-<label>.partial.jsonl`. On Ctrl-C or a crash the script writes a partial
report (marked PARTIAL RUN) and keeps the checkpoint. Rerun the same command with `--resume` to
skip the links already in the checkpoint; the final report merges both parts and the checkpoint is
deleted.

Paths: by default the script finds `docs/evals` by walking up from the source file or the current
directory. Where the repo's docs are absent (for example inside the Docker image) pass `--dataset`
and `--out`.

Tier 2: with `--tier2` (the default) the script first checks for `ffmpeg` and `faster-whisper` and
prints a warning if either is missing. The report records `tier2_available` and flags a run where
Tier 2 was enabled but unavailable, or enabled but never produced a result.

## Metrics

| Metric | Definition | Target |
|---|---|---|
| valid_json_rate | Model calls that returned schema-valid JSON, over all calls that got an answer. Timeouts, server errors and budget stops are counted but left out. | 100% |
| usable_rate | Recipe links that finished as `usable` (a draft with `needs_input` and `needs_tier2` false and confidence at least 0.75), over all recipe links. | at least 75% |
| ingredient_f1 | Micro-averaged F1 of loose name matching, over recipe links that have labels and produced a draft (usable or needs review). It is conditional on a draft: links that failed or needed pasted text are not in it, so read it together with usable_rate. Precision, recall and strict F1 are listed too. | at least 0.85 |
| tier1_p50_s | Median wall seconds for links that finished with a Tier 1 draft and made at least one model call (JSON-LD pages, which skip the model, are excluded). p90 is listed. Only meaningful with `--host-label vm`. | at most 60 s |
| plan_notes_p50_s | Median seconds of the plan-notes call on a fixed invented plan. Pending until JYR-32 wires the probe (`plan_notes.py`, `TODO(JYR-32)`). | at most 15 s |

Also reported: Tier 2 time, how many non-recipes were rejected or wrongly marked usable, outcome
counts, usable rate per platform, catalog match rate (`--catalog db`) and token totals.

A link ends in one outcome: `usable`, `needs_review` (a draft, but low confidence or incomplete),
`needs_paste` (no draft; the user would paste text), `not_a_recipe`, `failed`, `transient` (model
down or timed out) or `crashed`.

## Choosing the model

`compare` drops runs that miss any target, then picks the smallest model by `--params-b`, breaking
ties by the faster Tier 1 median. A target with no data (for example plan notes) makes the pick
provisional, and so does any run that was not on the VM (`--host-label vm`), because its timings
are not comparable to the target. If nothing qualifies it names the closest run instead. It warns
when runs used different dataset versions (the hash ignores line endings), hosts, link counts, or a
mix of `--include-candidates` and not.

## Privacy

Nothing is stored except what you see in a report: link ids, platforms, outcomes, ingredient names,
counts and timings. Captions, transcripts, titles, steps and audio are never written to results or
logs, and live fixture recording is forced off during a run. The links in `links.toml` are public
URLs you chose; do not commit private ones.

## Owner steps

- [ ] Collect 30 public links and fill in `links.toml`.
- [ ] Hand-label the ingredients and set the entries to `verified`.
- [ ] Set up the VM and `llama-server` for the 1.5B, 3B and 7B models.
- [ ] Run the three evals and `compare`.
- [ ] Commit the results and the decision file, and record the chosen model in the project docs.
- [ ] After JYR-32 merges, wire `plan_notes.load_probe` and rerun, so that target is not pending.
