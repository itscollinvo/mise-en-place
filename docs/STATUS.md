# Mise en Place: Project Status

**As of:** 2026-12-01 · `master` at the merge of PRs #43 and #44.

This is the handoff page. Start a new work session here, then check Linear (project "Mise en Place", team `JYR`) for the live state. Issue IDs map as `MEP-n` (docs/BACKLOG.md) = `JYR-(n+4)` (Linear).

## Where things stand

| Milestone | State | Linear issues done |
|---|---|---|
| M0 Foundations | Done | JYR-5 to JYR-13 |
| M1 Recipe library | Done | JYR-14 to JYR-19 |
| M2 Video import | Tiers 1, 2, and 3 and the import UI done; the eval set open | JYR-20 to JYR-23 |
| M3 Pricing and pantry | Done | JYR-25 to JYR-27 |
| M4 Planner | Candidate pool, CP-SAT core, relaxation/greedy fallback, and AI fill done; plan job, edits, and UI open | JYR-28 to JYR-31 |
| M5 Grocery list | Not started | — |
| M6 Polish and demo | Not started | — |

## Next unblocked issues

| Issue | What | Why it matters |
|---|---|---|
| JYR-32 (MEP-28) | Plan job: POST /plans, transformation notes, and explanation | Blocks all of M4 UI and M5. It wires in `needs_ai_fill` and `ai_fill`; the `planner/ai_fill_service.py` docstring gives the call order, including the cheap retry on `retry_with_ai_fill` |
| JYR-24 (MEP-20) | Extraction eval set: 30 links with a success-rate script | Decides the model, and is the first live run of Tiers 1 and 2 |

Critical path after that: JYR-33/34 → JYR-33/34 plan edits and week view → JYR-36 grocery builder → M5 and M6.

## Known gaps (not yet verified or not built)

**Never verified for real**
- No web screen has been checked in a browser: onboarding, library, recipe editor, pantry, import UI. Tests use mocked clients.
- No live platform fetch (TikTok, Instagram, Facebook, YouTube, recipe sites). yt-dlp and httpx are mocked.
- Tier 2 has never run live. yt-dlp audio download, ffmpeg, and faster-whisper are faked in tests, and the whisper model has never been downloaded. The Docker image (ffmpeg, `--extra whisper`) and the compose tmpfs and whisper-cache volume have not been built.
- AI fill has never called a real model. Its 300 s timeout for a ~4k-token answer on a CPU 3B model is a guess. Users with allergies or a diet may see few AI recipes survive, because an ingredient line that doesn't match the catalog drops the recipe.
- The llama.cpp server and the Qwen2.5-3B model have never run. LLM fixtures are hand-written. The model choice is unbenchmarked until JYR-24.
- Sign-in has never run against a real Supabase project.

**Spec gaps found during the build**
- Diet values: PRD US-2 lists omnivore and vegan, but the schema has vegetarian, pescatarian, halal, kosher, gluten_free, and dairy_free. Vegan has no rule.
- Tofu, tempeh, and seitan are categorized as `meat_seafood`. A name allow-list exempts them from the vegetarian and pescatarian rules. A plant-protein category would be the clean fix.
- Halal and kosher use a pork name heuristic. Gluten-free only knows `wheat`.
- Onboarding has no dislikes picker, and the library has no ingredient search, because the API has no ingredient lookup endpoint.
- Recipes have no "Ingredients verified" field (a PRD acceptance item), no per-ingredient cost, and no creator credit text (the web app builds one from `author_handle` and `platform`).
- `COMMON_UNITS` is copied from the API schema into the web app and can drift.
- Pantry items have no per-item staple flag. Staple status comes from the ingredient catalog.

**Housekeeping**
- The Supabase CLI is pinned to 2.122.1 in CI, because CLI v3 rejects the `[inbucket]` block in `supabase/config.toml`. Migrate it to `[local_smtp]` to unpin.
- `next build` failed once in CI fetching Google Fonts. If it recurs, switch to `next/font/local`.
- The LLM daily token cap can be overshot by one call. The 4k-token AI fill call makes the overshoot larger.
- Linear's GitHub integration does not close issues on merge yet. Issues are being marked Done by hand.

## Setup only the owner can do

These need accounts or credentials and are not in the repo:

1. Supabase project: URL, anon key, service role key, database password. Enable Email and Google providers and set the redirect URLs (apps/web/README.md).
2. Google Cloud OAuth client for "Continue with Google".
3. Vercel (web), Oracle Cloud Always Free VM (API, worker, LLM), DuckDNS subdomain (HTTPS). Needed for JYR-43.
4. GitHub Actions secrets for deploy: Supabase access token, DB password, project ref, VM SSH deploy key.
5. Confirm the Linear GitHub app has access to `itscollinvo/mise-en-place`.

## Working agreements

- One PR per Linear issue, on Linear's branch name (`collinvo26/jyr-<n>-...`). No AI attribution in commits or PRs.
- `master` is protected. Required checks: `changes`, `web`, `api`, `db`, `codegen`, `secrets`, `analyze (javascript-typescript)`, `analyze (python)`. Branches must be up to date before merging.
- Backend work goes to Sonnet agents, frontend to Haiku agents, planning to Opus. Each agent works in its own worktree and rebases on `master` before opening a PR.
- Any API change regenerates `packages/api-client` in the same PR (`pnpm gen:api`).
- New migrations get the next number (the latest is `0005_import_needs_input.sql`). Never edit an applied migration.
