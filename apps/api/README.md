# Mise en Place API

FastAPI service. All routes live under `/v1`. Errors use `{"error": {"code", "message"}}`.
Protected routes need `Authorization: Bearer <Supabase access token>`, verified against
`{SUPABASE_URL}/auth/v1/.well-known/jwks.json` (keys cached 10 minutes, `aud` must match).

## Run locally

```bash
cd apps/api
uv sync
export SUPABASE_URL=http://127.0.0.1:54321   # or put values in a .env file (never commit it)
uv run uvicorn mise.main:app --reload
curl localhost:8000/v1/health
```

Checks: `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy src`, `uv run pytest`.
Tests need no network; they stub the JWKS with a generated RSA key.

## Regenerate the TypeScript client

After any endpoint or schema change, from the repo root:

```bash
pnpm gen:api
```

This runs `uv run python -m mise.export_openapi > packages/api-client/openapi.json` and then
`openapi-typescript` to write `packages/api-client/src/schema.d.ts`. Commit the result in the same
PR. The `codegen` CI job fails if the committed client is stale. Only
`packages/api-client/src/index.ts` is hand-written.

## Environment variables

| Name | Required | Notes |
|---|---|---|
| `SUPABASE_URL` | yes (for auth) | Project URL; used to locate the JWKS |
| `SUPABASE_JWT_AUDIENCE` | no | Default `authenticated` |
| `DATABASE_URL` | for DB routes | Postgres connection string (service role). `postgresql://` is rewritten to `postgresql+asyncpg://`. Without it, DB routes return 503 |
| `LLM_BASE_URL` | for live LLM | llama-server address, e.g. `http://127.0.0.1:8080` |
| `LLM_MODE` | no | `fixture` or `live` (default `live`; the test suite sets `fixture`) |
| `LLM_DAILY_TOKEN_CAP_PER_USER` | no | Input + output tokens per user per UTC day. Default `200000` |
| `LLM_TIMEOUT_SECONDS` | no | Per-call timeout. Default `90` |
| `LLM_RECORD_FIXTURES` | no | `1` in live mode writes each answer to `tests/fixtures/llm/` |
| `IMPORTS_PER_DAY` | no | Recipe imports per user per UTC day. Default `15` |
| `TIER2_ENABLED` | no | `false` turns off audio transcription (Tier 2). Default `true` |
| `TIER2_TIMEOUT_SECONDS` | no | Whole audio path (download, ffmpeg, Whisper). Default `180` |
| `WHISPER_MODEL` | no | faster-whisper model size. Default `small` |
| `WHISPER_COMPUTE_TYPE` | no | Default `int8` |
| `WHISPER_CPU_THREADS` | no | Default `2` |
| `WHISPER_MODEL_DIR` | no | Where model files are cached. Default is the library's own cache |

## Tier 2 (audio transcription)

When a video's caption is thin or the draft is incomplete, the worker downloads the audio with
yt-dlp, converts it with ffmpeg and transcribes it with faster-whisper, then structures the recipe
again. It needs `ffmpeg` on the PATH and the optional extra (`uv sync --extra whisper`); the Docker
image has both. Without them, or with `TIER2_ENABLED=false`, imports stay on Tier 1 and Tier 3.

- Only videos of known duration up to 15 minutes are transcribed. YouTube videos that already have
  captions are skipped.
- The audio lives in a temp directory that is deleted on success, error, timeout and cancel.
  Nothing is stored.
- Any Tier 2 failure keeps the Tier 1 result; it never fails or retries the job.
- The Whisper model downloads on first use (about 500 MB for `small`).

Logs are JSON; the keys `allergies`, `diet`, `dislikes` and any key containing `token` or `secret`
are redacted.

## Profile endpoints

Both need a bearer token. The id always comes from the verified token, never the body.

| Method | Path | Notes |
|---|---|---|
| GET | `/v1/profile` | The caller's profile, or 404 `not_found` if none exists |
| PUT | `/v1/profile` | Upsert. Validates household_size 1-12, `weekly_budget_cents` > 0 (integer cents), 5-digit `zip`, diet and allergy enums, dislikes as ingredient uuids, cuisines from the controlled vocabulary. Sets `onboarded_at` on first save |

## Recipe endpoints

All need a bearer token. The owner always comes from the token. A recipe that is not the caller's
returns 404 `not_found` (never 403), the same as one that does not exist. The API uses the service
role, so every query in `mise.db.recipes` filters on `user_id`.

| Method | Path | Notes |
|---|---|---|
| GET | `/v1/recipes?cuisine=&q=&source_type=&cursor=&limit=` | Caller's recipes, newest first. `limit` 1-100, default 20. Response `{items, next_cursor}`; pass `next_cursor` back as `cursor` (opaque; a bad one is 400) |
| POST | `/v1/recipes` | Create a manual recipe (`source_type='manual'`), 201 with the full recipe |
| GET | `/v1/recipes/{id}?servings=` | Detail with ingredients and steps. `servings` (1-24) returns scaled quantities without saving; `servings` in the response is the target and `scaled_from_servings` the stored value. 422 `cannot_scale` if the recipe has no servings |
| PATCH | `/v1/recipes/{id}` | Edit any field. Only sent fields change; `null` clears nullable ones. `ingredients` and `steps`, when sent, replace the whole list |
| DELETE | `/v1/recipes/{id}` | 204. 409 `conflict` if a meal plan still uses it |

Validation: `servings` 1-24 (optional), `qty` >= 0 with at most 3 decimal places (extra places are
rounded half up; sent as a number), at least one ingredient and one step on create. `unit` is free
text stored as given (max 32 chars); `COMMON_UNITS` in `mise.schemas.recipes` is only a suggestion
list for the editor. Each ingredient line has `raw_text`, `qty`, `unit`, `prep_note`, `optional`.

Responses include, per ingredient, `ingredient_id`, `canonical_name` and `match_status`
(`matched` or `unmatched`).

**Canonicalization** (`mise.recipes.canonicalize`, SSD 4.4 steps 1 and 2): the name is lowercased
and tried against `ingredients.name` and `aliases` (then a naive singular form), then matched by
trigram: `name OPERATOR(extensions.%) q`, `extensions.similarity`, accepted at similarity >= 0.55
with a lead of >= 0.1 over the runner-up. Anything else is `unmatched`: `ingredient_id` is null
and `raw_text` is kept. LLM disambiguation is not part of this yet. On PATCH, a line sent with its
existing `id` and an unchanged name keeps its match; changed or new lines are re-canonicalized.

**Scaling** (`mise.recipes.scale`): `qty * target / stored`, in `Decimal`, rounded half up to 3
places once at the end. Missing quantities stay missing. The client shows fractions.

Ingredient names are never logged, only counts. `tests/test_recipes_db.py` (`-m db`) needs a
database with migrations and `supabase/seed.sql` applied.
## Pantry endpoints

All need a bearer token. The owner always comes from the token. An item that is not the caller's
returns 404 `not_found` (never 403) with the same body as a missing one. The API uses the service
role, so every query in `mise.db.pantry` filters on `user_id`.

| Method | Path | Notes |
|---|---|---|
| GET | `/v1/pantry?cursor=&limit=` | Caller's items sorted by ingredient name. `limit` 1-200, default 100. Response `{items, next_cursor}`; pass `next_cursor` back as `cursor` (opaque; a bad one is 400) |
| POST | `/v1/pantry` | Body `{ingredient_id, quantity?, unit?}`. 201 with the item. 404 if the ingredient is not in the catalog. 409 `conflict` if the caller already has that ingredient |
| PATCH | `/v1/pantry/{id}` | Change `quantity` and/or `unit`. Only sent fields change; `null` clears. An empty body is 422 |
| DELETE | `/v1/pantry/{id}` | 204 |

Each item has `id`, `ingredient_id`, `name`, `is_staple`, `quantity`, `unit`, `updated_at`.
`quantity` is `numeric(10,3)`: >= 0 with at most 3 decimal places (more is a 422, not rounded);
null means "have some". `unit` is free text stored as given (max 32). `is_staple` is the
ingredient's catalog flag, read-only: `pantry_items` has no such column (SSD 3.2), so it cannot be
sent (unknown body fields are 422). The duplicate rule follows the schema's
`unique (user_id, ingredient_id)`: POST never upserts, edit the existing item with PATCH. The
planner's use of the pantry ($0 pricing) is a later issue. Names are never logged, only ids.
`tests/test_pantry_db.py` (`-m db`) needs a database with migrations and `supabase/seed.sql`.

## Price endpoints

All need a bearer token. Money is integer cents. Overrides are scoped to the token's user.

| Method | Path | Notes |
|---|---|---|
| GET | `/v1/prices?zip=94110&ingredient_ids=<uuid>&ingredient_ids=<uuid>` | Package quotes for canonical ingredients. `zip` must be 5 digits (the first 3 are the region). 1 to 60 ids (422 beyond that), 404 if any id is not in the catalog. Ingredients nobody can price are left out of `quotes` |
| PUT | `/v1/prices/overrides/{ingredient_id}` | Set the caller's override. Body: `package_price_cents` (> 0), optional `package_size` plus `package_unit` (both or neither), optional `store_label`. 404 for an unknown ingredient |
| DELETE | `/v1/prices/overrides/{ingredient_id}` | Remove it (204, also when none was set). 404 for an unknown ingredient |

Each quote has `package_price_cents`, `package_size`, `package_unit`, `source` (`user`, `llm` or
`seed`), `confidence` and `expires_at`. Resolution order per ingredient (`mise.pricing.service`):

1. The caller's override (`user`, confidence 1).
2. The regional cache: an unexpired `price_estimates` row for the zip3 (`llm`).
3. The national seed: the `'000'` row (`seed`).
4. The LLM provider, only for ingredients with no price at all. Uncached ingredients go out in
   batches of at most 20 per call through `mise.llm`. Answers at or below 0 or above 10000 cents are
   dropped, confidence is capped at 0.4, and results are saved to `price_estimates` for the zip3
   with `expires_at = now() + 30 days`. If the model call fails (budget, timeout, bad output) those
   ingredients are simply left unpriced.

`mise.pricing.packages` has the purchase rounding (SSD 5.3) as pure functions: whole packages
`ceil((need - pantry) / package size)`, cost in cents, waste, and `plan_cost` which adds the $3
weekly staples allowance. Staples cost 0 at purchase. Units convert only within mass, volume or one
natural unit (each/dozen, bunch, head...); anything else raises `UnitError`.

The LLM price path is tested with `tests/fixtures/llm/price_ingredients.<hash>.json`. The hash
covers the prompt and schema, so changing `build_request` needs a re-record: run
`LLM_MODE=live LLM_RECORD_FIXTURES=1` against a local llama-server (see "LLM client"), call
`LLMPriceProvider.quote` with the ingredients in `tests/test_price_service.py`
(`FIXTURE_ITEMS`) and a clock fixed at 2026-11-30, and commit the new file. The checked-in file was
written by hand to match the current request, not recorded from a model.


## Planner candidate pool

`GET /v1/planner/pool` (bearer token, read-only, caller's recipes only; 404 if no profile) returns
`{eligible_count, eligible_recipe_ids, excluded: {allergen, unmatched_with_allergies, diet, disliked,
too_long, not_owned}}` so the app can show "12 recipes eligible". Logs carry counts only.

Rules live in `mise/planner/pool.py` (pure, no DB) and `mise/planner/diet.py`. Each excluded recipe
gets one reason, first match wins, in this order:

1. `not_owned`: recipe belongs to another user.
2. `allergen`: a matched ingredient's allergens intersect the profile allergies.
3. `unmatched_with_allergies`: the profile has any allergy and the recipe has any unmatched line
   (unknown is unsafe, so even a partly matched recipe is excluded). No allergies means unmatched
   lines never exclude.
4. `diet`: a matched ingredient breaks a diet rule (vegetarian, pescatarian, gluten_free,
   dairy_free, halal, kosher). Unmatched lines are not checked against diet.
5. `disliked`: the recipe contains a profile dislike (ingredient id).
6. `too_long`: `cook_minutes` is above `profile.max_cook_minutes` (unknown cook time is kept).

Diet gaps: `vegan` is not in the schema's diet enum, so it has no rule; the catalog has no
pork/alcohol flags, so halal and kosher use a name-token pork heuristic and cannot check alcohol,
slaughter, or meat-dairy mixing; gluten_free only knows `wheat`; tofu, tempeh, and seitan are filed
under `meat_seafood` in the catalog, so a name allow-list exempts them. AI fill (pool under 12
recipes or fewer than 4 cuisines) is a later issue.

## Plan edits (lock, swap, regenerate)

A `ready` or `active` plan is edited in place (SSD 6.7); `generating`, `infeasible` and `archived`
plans answer 409 `plan_not_editable`. All four routes filter on the caller's id: someone else's
plan, or a meal of another plan, is a 404. `PlanOut.updated_at` is the plan's version. Every edit
moves it, and `expected_updated_at` (optional, on lock and swap) turns an out-of-date client into
409 `plan_stale`.

| Route | What it does |
|---|---|
| `PATCH /v1/plans/{id}/meals/{meal_id}` `{locked, expected_updated_at?}` | Lock or unlock a dinner. Returns the plan. |
| `GET /v1/plans/{id}/meals/{meal_id}/alternatives` | Up to three recipes that can replace the dinner, best first, each with the new plan total, the cost change and the dependent leftover dinner it would re-solve. Empty list when none fit. |
| `POST /v1/plans/{id}/meals/{meal_id}/swap` `{recipe_id, expected_updated_at?}` | Apply one. Returns the plan. |
| `POST /v1/plans/{id}/regenerate` | 202 `{plan_id, job_id, status: "regenerating"}`. Rebuilds the whole week in the background. |

**Lock, alternatives and swap never call the model.** Prices come from user overrides, the regional
cache and the national seed (`NoProvider`), explanations and leftover notes are the deterministic
templates (`notes_source = "template"`), and every solve is bounded (2 s per CP-SAT attempt; 9 s
for a list, 6 s for a swap). A swap re-solves the week with every other dinner fixed (recipe and
leftover link), keeps the pool's allergy, diet, dislike and cook-time filters and the plan's
budget, and refuses a result that relaxes the variety rules beyond what the plan already relaxed.
It rewrites each dinner's cost, the total, the explanation and the notes.

* **Leftovers.** Swapping out a producer re-solves its dependent dinner when that is not locked. If
  the dependent is locked, the new recipe must make the same leftovers (`locked_dependent` 409
  otherwise). Swapping a consumer drops the link and the producer cooks its normal size.
* **Locks.** A locked dinner cannot be swapped (`meal_locked`) and is never dropped. A regeneration
  that cannot keep one (the recipe is deleted, unpriced, or the profile now forbids it) changes
  nothing: the request answers 409 `locked_meal_ineligible` before it costs anything, and the job
  re-checks and ends with outcome `locked_ineligible`. A plan that still holds a dinner the profile
  forbids refuses swaps with 409 `plan_outdated` (regenerate it), except that dinner itself can be
  swapped away.
* **Versions.** A write re-reads, under the profile and plan row locks, the plan version, every
  meal row with its recipe, lock and leftover link, the profile version and the version of each
  recipe written, and fails with `plan_stale` (nothing written) if any moved. Writes are one
  transaction.
* **Regeneration** is the `generate_plan` job with `payload.mode = "regenerate"` (and the plan
  version it was queued for). It takes one unit of the daily plan limit
  (`PLAN_GENERATIONS_PER_DAY`, shared with `POST /v1/plans`; 429 `rate_limited` at the limit). A
  regeneration already queued or running is returned as is and costs nothing, and lock, swap and
  alternatives answer 409 `plan_regenerating` while one runs. It uses the same pool, AI fill,
  pricing, solver and notes steps as a first generation, with the locked dinners fixed, and
  replaces the week in place (same plan id, same meal rows, locks kept) only if it found one and
  nothing it read has changed. Every other ending leaves the plan exactly as it was, and
  `PlanOut.regeneration` says what happened: `running`, `applied`, `infeasible`,
  `locked_ineligible`, `stale` or `failed` (with a message). The next edit clears that notice.

Out of scope here: serving edits, the swap and lock UI, and regenerating a single day.

## Import endpoints (tier 1 video extraction)

Paste a TikTok, Instagram, Facebook or YouTube link (or a recipe web page, below); the worker
reads public metadata and captions and structures them into a **draft** recipe (SSD 4). A draft is not a saved recipe: the
confirm step is a later issue. Both endpoints need a bearer token.

| Method | Path | Notes |
|---|---|---|
| POST | `/v1/recipes/import` | Body `{"url"}`. `202 {job_id, status:"queued", cached:false}`, or `200 {job_id, status:"succeeded", cached:true}` on a cache hit. `400` for a bad or private URL, `429 rate_limited` past the daily limit |
| GET | `/v1/jobs/{id}` | Owner only (`404` for anyone else). Returns `status`, and once `succeeded` the `draft`, `extraction_confidence`, `model_used`, `needs_tier2`, `needs_input`; once `failed`, `error_code` and `error` |

Rules:

- **URL checks** (`mise/extraction/urls.py`): only `http`/`https`, no credentials, no custom port.
  The URL is normalized (lowercase host, `m.`/`www.` folded to one host, tracking params such as
  `utm_*`, `igsh`, `si`, `fbclid` and the fragment dropped; `youtu.be` and `/shorts/` rewritten to
  the watch URL) and `sha256` of the result is the cache key. Short-link hosts (`vm.tiktok.com`,
  `fb.watch`) are not expanded; yt-dlp follows them. Any other host is a web page (see "Web page
  import" below).
- **SSRF:** the host is resolved and every address must be globally routable. Private, loopback,
  link-local, CGNAT, multicast and reserved ranges, IP literals in those ranges, `localhost` and
  `.local`/`.internal` names are rejected. The check runs again in the worker, since DNS can change
  after the request. Error codes: `unsupported_scheme`, `invalid_url`, `blocked_host`,
  `unresolvable_host`, `unsupported_url`.
- **Daily limit:** `IMPORTS_PER_DAY` (default 15) per user per UTC day, counted in
  `usage_counters.imports` before the job is enqueued (and refunded if enqueueing fails). A cache
  hit does not count. A user needs a profile row first (created by `GET /v1/me`).
- **Cache:** a succeeded draft for the same URL hash from any user in the last 90 days is copied
  into a new, already-succeeded job for the caller (`model_used: "cache"`, `cached: true`), at zero
  model cost. Copies are never used as a cache source themselves, so the 90 days do not extend.

Job lifecycle for `extract_recipe` (handler in `mise/extraction/handler.py`, registered when
`mise.worker` starts; payload `{"url", "url_hash"}`):

1. `queued` -> `running` (the normal queue rules below apply).
2. Re-validate the URL and look up the cache again (another user may have finished it meanwhile).
3. yt-dlp metadata (`skip_download`, `no_playlist`, no cookies or login, 20 s, videos over 60 min
   rejected). Only title, caption, uploader, duration and chapters are kept.
4. YouTube only: English captions from `youtube-transcript-api` (manual first, then auto, 10 s). A
   missing transcript is not an error.
5. Thin-text rule (`mise/extraction/heuristic.py`): the text passes with at least 3 lines holding a
   quantity plus a unit, or an "Ingredients" header. The structuring call runs either way; a
   failing text only sets `needs_tier2` in the result.
6. One structuring call (`mise/extraction/structurer.py`, call name `save_recipe`, `max_tokens` 900,
   caption and transcript each cut to 6000 characters, wrapped in `<caption>`/`<transcript>`
   delimiters as untrusted data, tag-like text inside them neutralized). The answer is validated
   against the schema by the LLM client.
7. Each ingredient `name` goes through `mise.recipes.canonicalize`: matched lines carry
   `ingredient_id`, the rest stay `unmatched` with `raw_text`.
8. The job ends `succeeded` with `result = {tier, platform, source_url, author_handle, draft,
   extraction_confidence, model_used, needs_tier2, needs_input, cached}`. `needs_tier2` is true when
   the text was thin or the recipe incomplete (tier 2 is a later issue); `needs_input` is true when
   confidence is below 0.6.

Errors: network, 429, 5xx, a timeout, or an unreachable model raise `TransientJobError` (retried
with backoff). Private, removed, login-gated, unsupported, too-long or non-recipe videos fail at
once with `error_code` `PRIVATE_VIDEO`, `UNSUPPORTED_URL`, `TOO_LONG`, `NO_TEXT`, `NOT_A_RECIPE`,
`STRUCTURING_FAILED` or `LLM_BUDGET_EXCEEDED`; any other failure reads `EXTRACTION_FAILED`.
Instagram often blocks anonymous access, which shows up as `PRIVATE_VIDEO` ("Paste the caption
instead"). Captions, titles, drafts and URLs are never logged (counts and error types only).

### Re-record the extraction fixtures

The structuring call is tested with `tests/fixtures/llm/save_recipe.<hash>.json` for four sample
captions (one per platform, in `tests/extraction_samples.py`) and one web page without JSON-LD
(`tests/fixtures/web/no_jsonld.html`, whose title and cleaned text the recorder sends with the web
system prompt). The checked-in files were written by
hand to match the current request, not recorded from a model. The hash covers the system prompt,
schema and message layout, so changing `mise/extraction/structurer.py` needs new fixtures. Delete
the old `save_recipe.*.json` files, then either record real answers against a local llama-server:

```bash
cd apps/api
LLM_MODE=live LLM_RECORD_FIXTURES=1 LLM_BASE_URL=http://127.0.0.1:8080 \
  uv run python tests/record_extraction_fixtures.py
```

or write the hand-made answers with
`uv run python tests/record_extraction_fixtures.py --handwritten`. Commit the new files and re-run
`uv run pytest`.

### Web page import (URL path)

Any `http`/`https` link that is not one of the four video hosts is a web page (`platform: "web"`).
It goes through the same endpoints, daily limit (15, a cache hit is free), cache (normalized URL
hash, 90 days) and job result shape as video imports. Code: `mise/extraction/web.py` (fetch),
`jsonld.py` (parse), `pagetext.py` (clean), and `run_web_extraction` in `service.py`, which runs
inside the same `extract_recipe` job handler.

1. **Fetch.** `httpx`, 10 s in total, `User-Agent: MisePlanner/0.1 (+recipe import)`, no cookies.
   At most 3 redirects, followed by hand: every hop (scheme `http`/`https`, no credentials, no
   custom port, DNS resolved with every address public) is checked like the first URL, and a
   private target is never requested (`UNSUPPORTED_URL`). The body is read as a stream and cut off
   at 5 MB (`FETCH_FAILED`, "too large"). Only `text/html` is accepted. `429`, `408`, `5xx`,
   timeouts and network errors are transient (retried); other `4xx` fail at once with
   `FETCH_FAILED`. The web fetcher connects directly to a checked IP address for each hop and
   uses the original hostname for the HTTP Host header and TLS certificate verification.
2. **JSON-LD first.** Every `<script type="application/ld+json">` is parsed (a bare object, a
   list, `@graph` and `mainEntity` are searched; invalid blocks are skipped). The first object
   whose `@type` is or contains `Recipe` is used. Mapped: `name` (title), `recipeIngredient`
   (raw text kept; quantity, a known unit, name and a note after a comma parsed with a simple
   regex), `recipeInstructions` (string, list of strings, `HowToStep`, `HowToSection`),
   `recipeYield` (first integer, 1 to 24), `recipeCuisine` (only when it matches the controlled
   list), `totalTime` else `cookTime` (ISO 8601, minutes), `author.name` (as `author_handle`).
   Anything the page does not give stays null or empty; tags, leftovers and step timers are
   never filled. With a title, at least one ingredient and one step the draft is used as is:
   no model call, `model_used: "jsonld"`, `extraction_confidence: 0.9`.
3. **Model fallback.** With no recipe, or an incomplete one, the page's visible text goes to the
   same `save_recipe` call: `script`, `style`, `nav`, `footer`, `header` (and `noscript`, `svg`,
   `template`, `iframe`) removed, whitespace collapsed, cut to 6000 characters, sent inside the
   `<caption>` delimiter with tag-like text neutralized, under a web variant of the system prompt
   (`WEB_SYSTEM_PROMPT`, so the video fixtures keep their hashes). The same token cap and
   `is_recipe` / `confidence` / `is_recipe_complete` handling as tier 1 applies.
4. **Result.** Same fields as a video job. `needs_tier2` is always false (a page has no audio);
   `needs_input` is true when confidence is below 0.6 or the model says the recipe is incomplete,
   which is when the client should offer paste-text.

Error codes: `UNSUPPORTED_URL`, `FETCH_FAILED`, `NO_TEXT` (no visible text), `NOT_A_RECIPE`,
`STRUCTURING_FAILED`, `LLM_BUDGET_EXCEEDED`. Page text, titles and URLs are never logged.

## Job queue and worker

Background work runs through the Postgres `jobs` table (SSD 1.2, 4.5). There is no HTTP endpoint
for generic jobs; code enqueues with `PgJobQueue.enqueue(kind, payload, user_id, run_after)` from
`mise/jobs/queue.py`. Handlers are registered by kind in `mise/jobs/handlers.py` (`noop` and `extract_recipe`).

Run the worker (needs `DATABASE_URL`, migrations through `0004_job_kind_extract.sql` applied):

```bash
cd apps/api
uv run python -m mise.worker
```

Use a direct or session-mode connection string. `LISTEN jobs_new` does not work through a
transaction-mode pooler; if listening fails the worker logs `listen_error` and falls back to
1 s polling.

Lifecycle: `queued` -> `running` (claimed with `FOR UPDATE SKIP LOCKED`, `attempts + 1`, 5 minute
lease in `lease_expires_at`) -> `succeeded` (`result` stored) or `failed` (`error` stored).
A failed attempt that may be retried goes back to `queued` with a later `run_after`.
The worker polls every 1 s when idle and wakes early when an insert fires `pg_notify('jobs_new')`.
It runs 2 jobs at once and handles SIGTERM/SIGINT by finishing in-flight jobs, then exiting.

Retry rules:

- Raise `TransientJobError` for network, 429 and 5xx errors. The job retries after
  `2^attempts * 10` seconds (20 s, 40 s, 80 s, 160 s) until `attempts` reaches the max (default 5),
  then fails. A handler that exceeds its 240 s timeout counts as transient.
- Raise `PermanentJobError`, or any other exception, to fail at once with no retry. An unknown job
  kind is permanent. `jobs.error` holds `ExceptionType: message` (500 characters max).
- If a worker dies, its job stays `running` until the lease expires, then it is returned to the
  queue (or failed if attempts are used up). Handlers should be idempotent.

Logs record `worker_started`, `job_claimed`, `job_completed`, `job_retried`, `job_failed` with a
short job id (8 characters), kind and attempt. Payloads, user ids and diet or allergy data are never
logged.

Tests: the queue rules and worker loop run against an in-memory fake. The SKIP LOCKED and lease
tests are marked `db` and skipped unless `DATABASE_URL` is set; run them with
`DATABASE_URL=... uv run pytest -m db` against a database with the migrations applied (the `db` CI
job does this against `supabase start`).

## Database layer

`mise.db` holds the async SQLAlchemy engine (`DATABASE_URL`, asyncpg), the `get_session` dependency
and ORM models. Migrations stay in `supabase/migrations`; do not create tables from the models.

The API connects with the service role, so RLS does not apply. Every query must filter on the
`user_id` from `current_user`.

Integration note: tests use an in-memory fake repo and need no database. To check against Postgres,
run `supabase start`, apply the migrations, set `DATABASE_URL` to the local connection string, start
the API, and call `PUT` then `GET /v1/profile` with a token for a user that exists in `auth.users`
(`profiles.id` references it).

## LLM client

`mise.llm.client.LLMClient` is the only path to the model (SSD section 9). It posts to
`{LLM_BASE_URL}/v1/chat/completions` with `response_format: {"type": "json_schema", ...}`, a fixed
system prompt first (for the server's KV cache), `cache_prompt: true`, and a caller-set
`max_tokens`. It validates the answer against the schema (`LLMSchemaError` on mismatch) and returns
the parsed object plus input/output token counts. Prompts and answers are never logged, only the
call name and token counts.

Errors (`mise.llm.errors`): `LLMBudgetExceeded` (daily cap reached, model not called),
`LLMSchemaError`, `LLMTimeout`, `LLMUnavailable`, `LLMFixtureMissing`.

- **Budget:** before each live call the day's `llm_input_tokens + llm_output_tokens` in
  `usage_counters` must be below the cap; afterwards the call's tokens are added (upsert on
  `user_id, day`). Failed schema checks still count, since the tokens were spent.
- **One call at a time:** an `asyncio.Semaphore(1)` per client, matching `--parallel 1` on the
  server. Share one client per process.
- **Fixture mode** (`LLM_MODE=fixture`): no network and no database. The request payload is hashed
  and the answer is read from `tests/fixtures/llm/<call name>.<first 16 hex of sha256>.json`
  (`{"response": {...}, "usage": {"input_tokens": n, "output_tokens": n}}`). A missing file raises
  `LLMFixtureMissing` naming the expected path. To record one, start llama-server, run the call with
  `LLM_MODE=live LLM_RECORD_FIXTURES=1`, and commit the new file. Any change to the prompt or
  schema changes the hash and needs a re-record. Never record fixtures from real users' data.

### Run the model server

```bash
llama-server -m models/qwen2.5-3b-instruct-q4_k_m.gguf --port 8080 --parallel 1
export LLM_BASE_URL=http://127.0.0.1:8080
```

Checked against the llama.cpp server README: `-m`, `--port`, `--parallel/-np`, `--jinja` (already
the default, so optional), `cache_prompt` (request field, default true) and schema output via
`response_format` with `type: json_schema` need no extra flag. The usage fields are
`prompt_tokens` and `completion_tokens`. Not verified: running a live server (none here), and
flags such as `-c` or `--cache-reuse`, which are tuning options. The `models/` directory is
gitignored; download the GGUF yourself.

## Extraction eval

`mise.evals` measures extraction success rate, ingredient F1 and timing against a hand-labelled set of
links, to choose the model size (JYR-24). It runs the real import flow with no database and writes
results under `docs/evals/`. Setup, labelling rules, commands and metric definitions are in
[docs/evals/README.md](../../docs/evals/README.md). Quick check of the dataset:

```bash
uv run python -m mise.evals.extraction validate
```
