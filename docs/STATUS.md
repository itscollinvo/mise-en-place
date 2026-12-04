# Mise en Place: Project Status

**As of:** 2026-12-02 · `master` at the merge of PR #48. JYR-31, JYR-21, and JYR-32 are Done; JYR-24 is In Progress (owner steps below).

This is the handoff page. Start a new work session here, then check Linear (project "Mise en Place", team `JYR`) for the live state. Issue IDs map as `MEP-n` (docs/BACKLOG.md) = `JYR-(n+4)` (Linear).

## Where things stand

| Milestone | State | Linear issues done |
|---|---|---|
| M0 Foundations | Done | JYR-5 to JYR-13 |
| M1 Recipe library | Done | JYR-14 to JYR-19 |
| M2 Video import | Tiers 1, 2, and 3, the import UI, and the eval harness done. The eval run waits on the owner (see below) | JYR-20 to JYR-23. JYR-24 is In Progress |
| M3 Pricing and pantry | Done | JYR-25 to JYR-27 |
| M4 Planner | Backend core done: pool, CP-SAT, fallback, AI fill, and the plan job (`POST /v1/plans`). Edits and UI open | JYR-28 to JYR-32 |
| M5 Grocery list | Not started | — |
| M6 Polish and demo | Not started | — |

## Next unblocked issues

| Issue | What | Why it matters |
|---|---|---|
| JYR-33 (MEP-29) | Plan edits: lock, swap (top 3 alternatives), regenerate | Backend. Blocks the swap/lock UI (JYR-35) |
| JYR-34 (MEP-30) | Plan week view (`/plan`) | Frontend. First UI on top of `GET /v1/plans/{id}` |
| JYR-36 (MEP-32) | Grocery list builder | Backend. Starts M5 |
| JYR-42 (MEP-38) | Seeded demo account and starter library | Backend. A demo login gets a full plan within 10 s |
| Follow-up | Wire `evals/plan_notes.load_probe` to the JYR-32 notes call | Small. Without it, the eval's plan-notes target stays "pending" |

Critical path: JYR-33/34 → JYR-35 → JYR-36/37 → M5 UI → M6.

**JYR-24 owner steps** (the harness is merged; see `docs/evals/README.md`):
1. Collect 30 public links (8 TikTok, 8 Instagram, 8 YouTube, 6 Facebook; about 3 non-recipes; a mix with and without captions).
2. Hand-label each link's ingredients in `docs/evals/links.toml` (`|` for synonyms), set `status = "verified"`, and check with `uv run python -m mise.evals.extraction validate`.
3. On the VM: install ffmpeg, `uv sync --frozen --extra whisper`, and download the Qwen2.5 1.5B, 3B, and 7B instruct Q4_K_M GGUFs.
4. For each model: `llama-server -m <gguf> --port 8080 --parallel 1`, then `run --label <name> --params-b <n> --host-label vm`.
5. `compare ../../docs/evals/results/*.json` (exit 0 = a pick, 3 = no model qualifies). Commit the results and the decision file.

## Known gaps (not yet verified or not built)

**Never verified for real**
- No web screen has been checked in a browser: onboarding, library, recipe editor, pantry, import UI. Tests use mocked clients.
- No live platform fetch (TikTok, Instagram, Facebook, YouTube, recipe sites). yt-dlp and httpx are mocked.
- Tier 2 has never run live. yt-dlp audio download, ffmpeg, and faster-whisper are faked in tests, and the whisper model has never been downloaded. The Docker image (ffmpeg, `--extra whisper`) and the compose tmpfs and whisper-cache volume have not been built.
- AI fill has never called a real model. Its 300 s timeout for a ~4k-token answer on a CPU 3B model is a guess. Users with allergies or a diet may see few AI recipes survive, because an ingredient line that doesn't match the catalog drops the recipe.
- The plan notes and explanation have never come from a real model. The 400-token cap and 60 s timeout are untested. The db e2e test takes the template path.
- No seed ingredient has `shelf_life_days`, so `perishable` is empty and the solver's waste and sharing scores do nothing yet.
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

## Starting a new thread

Suggested kickoff prompt:

> Mise en Place: read docs/STATUS.md, then continue with the next unblocked Linear issues (JYR-33 and JYR-34). Use Opus (medium effort) for planning and Sonnet for coding and review. Ask before merging.

Notes for the next session:
- Check Linear first: issues don't auto-close, so the state there may lag merged PRs.
- `master` moves under open PRs. Run `gh pr update-branch <n>` and wait for CI before merging.
- On Windows, `python` is not on PATH. Use `uv run` in `apps/api`, or `apps/api/.venv/Scripts/python.exe`.
- Old agent worktrees under `.claude/worktrees/` and `~/.t3/worktrees/mise-en-place/` are all merged and can be removed (`git worktree remove <path>`).
- Long Sonnet coding agents can stall on the 600 s watchdog. Check the worktree and resume the agent with SendMessage rather than restarting.

## Working agreements

- One PR per Linear issue, on Linear's branch name (`collinvo26/jyr-<n>-...`). No AI attribution in commits or PRs.
- `master` is protected. Required checks: `changes`, `web`, `api`, `db`, `codegen`, `secrets`, `analyze (javascript-typescript)`, `analyze (python)`. Branches must be up to date before merging.
- Planning goes to Opus (medium effort). Coding and review go to Sonnet agents. Each agent works in its own worktree and rebases on `master` before opening a PR.
- Any API change regenerates `packages/api-client` in the same PR (`pnpm gen:api`).
- New migrations get the next number (the latest is `0006_plan_job.sql`). Never edit an applied migration.
