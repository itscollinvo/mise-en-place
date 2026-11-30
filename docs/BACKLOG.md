# Mise en Place: Implementation Backlog

This backlog is ready to import into Linear: one Linear issue per row, and **one PR per issue**.

- **Linear:** these IDs map to Linear as `JYR-(n+4)`, so MEP-1 is JYR-5. Branches use Linear's generated name, `collinvo26/jyr-<n>-<slug>`, and PR titles start with the Linear ID, so Linear links them automatically.
- **Owner:** **BE** is the backend agent (Sonnet), **FE** is the frontend agent (Haiku), and **PL** is planning (Opus). If an agent is blocked, the issue escalates to Opus.
- **Done when:** the acceptance criteria (AC) are met, CI is green (lint, typecheck, tests, and the codegen check), and a code review has passed.
- **Spec refs:** `PRD §x` is [PRD.md](./PRD.md) and `SSD §x` is [SSD.md](./SSD.md).
- **Parallelism:** within a milestone, BE and FE issues with no dependency between them run in parallel worktrees.

---

## M0: Foundations

| ID | Title | Owner | Depends | Acceptance criteria | Spec |
|---|---|---|---|---|---|
| MEP-1 | Monorepo scaffold (pnpm + uv), root scripts, docker-compose | BE | — | `pnpm dev` starts web, api, and worker. `pnpm lint/typecheck/test` run across workspaces. | SSD §2 |
| MEP-2 | CI pipeline: GitHub Actions, path-filtered lint, typecheck, unit tests, codegen check, DB tests, gitleaks, Dependabot | BE | 1 | Runs on every PR in under 10 min. Failing checks block merge once branch protection is available (SSD §10.4, R12). | SSD §10.4 |
| MEP-3 | Supabase project, `0001_init.sql` schema, `0002_rls.sql` policies | BE | 1 | All SSD §3 tables exist. RLS tests prove user A can't read user B's rows. | SSD §3 |
| MEP-4 | Canonical ingredients seed (~400, with allergens, category, package sizes) | BE | 3 | `seed.sql` loads, and pg_trgm fuzzy match returns sensible top-3 results | SSD §3, §4 |
| MEP-5 | FastAPI skeleton: config, Supabase JWT auth dependency, `/v1/health`, OpenAPI export plus `pnpm gen:api` and the codegen-check workflow | BE | 1, 3 | A stale client fails CI. An authenticated test endpoint is covered by a test. | SSD §2.1, §7 |
| MEP-6 | Postgres job queue (`jobs` table, `SKIP LOCKED`) and worker loop | BE | 3, 5 | Concurrent workers never double-claim a job. Retries, backoff, and timeouts are tested. | SSD §1, §4 |
| MEP-7 | `llm/client.py` wrapper for the local llama.cpp server: JSON-schema output, a stable prompt prefix, `usage_counters` token caps | BE | 5 | Hitting a cap raises a typed error. Tests use a mocked client. | SSD §9 |
| MEP-8 | Web scaffold: Next.js 15, Tailwind, shadcn, design tokens (cream/herb-green, Fraunces + Inter), light/dark, app shell and nav | FE | 1 | The shell renders at 375 px and on desktop. Tokens are documented. | SSD §8, PRD §8 |
| MEP-9 | Supabase Auth on web (magic link + Google), protected routes, API client wired with the JWT | FE | 5, 8 | Sign in, sign out, and redirect all work. The client sends the bearer token. | SSD §8 |

## M1: Recipe library

| ID | Title | Owner | Depends | Acceptance criteria | Spec |
|---|---|---|---|---|---|
| MEP-10 | Profile API (household, budget cents, ZIP, diet, allergies, dislikes, cuisines) | BE | 5 | Allergies are never logged (a test asserts this) | PRD US-2, SSD §7 |
| MEP-11 | Onboarding flow (`/onboarding`), with the allergy disclaimer | FE | 9, 10 | All fields validate. The disclaimer is shown and acknowledged. | PRD US-2, US-3 |
| MEP-12 | Recipes CRUD API, canonicalization service, and scaling | BE | 4, 5 | Unmatched ingredients keep `raw_text`. Scaling math is unit-tested. | SSD §3, §4 |
| MEP-13 | URL import via schema.org JSON-LD, with an LLM fallback | BE | 6, 7, 12 | Fixtures from 5 recipe sites parse | PRD FR-8 |
| MEP-14 | Library page (`/library`): search by name, cuisine, or ingredient | FE | 9, 12 | Empty state, search, and filters work on mobile | PRD US-9 |
| MEP-15 | Recipe detail and editor (`/recipes/[id]`), with servings scaling and creator credit | FE | 12 | Every field is editable. The "Ingredients verified" toggle works. | PRD US-8 |

## M2: Video import

| ID | Title | Owner | Depends | Acceptance criteria | Spec |
|---|---|---|---|---|---|
| MEP-16 | Tier 1: yt-dlp metadata, YouTube transcript, and local LLM structuring (with confidence and completeness) | BE | 6, 7, 12 | Recorded fixtures for TikTok, Instagram, Facebook, and YouTube pass. Results are cached by URL hash. | SSD §4 |
| MEP-17 | Tier 2: audio download, ffmpeg, and faster-whisper (small, int8), with temp audio deleted | BE | 16 | The 15-minute cap is enforced, no media is persisted, and there's a feature flag to disable the tier | SSD §4, PRD FR-7 |
| MEP-18 | Tier 3: `needs_input` status, `POST /jobs/{id}/text`, `POST /jobs/{id}/confirm` (draft → recipe) | BE | 16 | The full job state machine is tested | SSD §4, §7 |
| MEP-19 | Import UX: paste hero, job progress polling, `/import/[jobId]/review` editor, and manual-paste fallback | FE | 15, 18 | Progress labels follow the job status. Review saves through the confirm endpoint. | PRD US-4–6 |
| MEP-20 | Extraction eval set: 30 links, with a script that reports the success rate | BE | 17 | Success rate is at least 75%. Also record p50 time per import and the model decision (SSD §9.1) in `docs/evals/` | PRD §9 |

## M3: Pricing and pantry

| ID | Title | Owner | Depends | Acceptance criteria | Spec |
|---|---|---|---|---|---|
| MEP-21 | `PriceProvider` interface, `LLMPriceProvider` (ZIP3, with a TTL cache), and package rounding | BE | 7, 4 | Batch estimates use one local LLM call. Seeded prices win. Results are cached. Overrides win. | SSD §5 |
| MEP-22 | Prices API: `GET /prices`, `PUT /prices/overrides/{ingredient_id}` | BE | 21 | An override changes the next plan's cost | PRD FR-11 |
| MEP-23 | Pantry API and page (`/pantry`), with quick-add staples | BE + FE | 12 / 9 | Pantry items cost $0 in the planner | PRD US-10 |

## M4: Planner

| ID | Title | Owner | Depends | Acceptance criteria | Spec |
|---|---|---|---|---|---|
| MEP-24 | Candidate pool: allergy and diet hard filters, plus dislikes | BE | 12, 10 | An unknown ingredient with allergies present is excluded (tested) | SSD §6.2 |
| MEP-25 | CP-SAT model: budget, cuisine adjacency, diversity, packages, pantry, and leftover pairs | BE | 21, 24 | Property tests confirm the budget and adjacency rules always hold. Solves within 5 s on a 60-recipe pool. | SSD §6.4 |
| MEP-26 | Relaxation ladder, `min_feasible_budget_cents`, and greedy fallback | BE | 25 | Infeasible cases return an actionable message | SSD §6.4–6.5 |
| MEP-27 | AI-fill (`propose_recipes`), with output run through canonicalization and the allergy filter | BE | 24, 7 | AI recipes are labeled and never bypass the filters | SSD §6.3 |
| MEP-28 | Plan job, `POST /plans`, and local LLM transformation notes plus explanation (with templated fallback) | BE | 25, 26, 27 | End-to-end test: profile → plan ready | SSD §6.1, §6.6 |
| MEP-29 | Plan edits: lock, swap (top 3 alternatives), regenerate | BE | 28 | Swapping a producer re-solves its dependent leftover day | SSD §6.7 |
| MEP-30 | Plan week view (`/plan`): 7 cards, leftover connectors, budget bar, explanation | FE | 28 | Readable at 375 px. AI and estimate labels are visible. | PRD US-11–16 |
| MEP-31 | Swap and lock UI, regenerate, and infeasible-state UX | FE | 29, 30 | All of the SSD's planner error states have designed UI | PRD US-14, FR-21 |

## M5: Grocery list

| ID | Title | Owner | Depends | Acceptance criteria | Spec |
|---|---|---|---|---|---|
| MEP-32 | Grocery list builder: merge quantities, normalize units, round to packages, subtract pantry, group by aisle | BE | 28 | Unit-conversion table is tested. Leftover package quantities are tracked. | SSD §5.3 |
| MEP-33 | Grocery API: check items, export (text and CSV), share token, `GET /share/{token}` | BE | 32 | The share link is read-only and its token can be revoked | PRD FR-24–25 |
| MEP-34 | Grocery mode (`/plan/[id]/grocery`): large tap targets, check-off, wake lock, export and share | FE | 33 | Usable one-handed. State persists. | PRD US-17–19 |
| MEP-35 | Public share page (`/share/[token]`) | FE | 33 | No auth needed and no personal data shown | PRD US-19 |

## M6: Polish and demo

| ID | Title | Owner | Depends | Acceptance criteria | Spec |
|---|---|---|---|---|---|
| MEP-36 | Accessibility pass (WCAG 2.2 AA), empty, loading, and error states | FE | 34 | axe shows no serious violations on the main routes | PRD §7 |
| MEP-37 | Playwright smoke tests: onboarding → import → plan → grocery | FE | 34 | Runs in CI against a seeded local stack | SSD §10 |
| MEP-38 | Seeded demo account and starter library | BE | 28 | A demo login gets a full plan within 10 s | PRD §12 |
| MEP-39 | CD pipeline: `deploy.yml` (migrations, SSH deploy to the Oracle VM with health check and rollback), Vercel web deploy, env and secrets docs | BE | 37 | A public demo URL works end to end. A merge to `master` deploys, and a failed health check rolls back. | SSD §10.6 |
| MEP-40 | README and case study (architecture diagram, eval results, screenshots) | PL | 39 | The portfolio page is ready | — |

## Phase 2: Kroger (not scheduled)

| ID | Title | Owner | Spec |
|---|---|---|---|
| MEP-41 | Kroger OAuth and `store_connections` | BE | SSD §11 |
| MEP-42 | Store locator by ZIP and store picker UI | BE + FE | SSD §11 |
| MEP-43 | `KrogerPriceProvider` and `store_product_map` (ingredient → product) | BE | SSD §11 |
| MEP-44 | `CheckoutProvider`: add the grocery list to the Kroger cart | BE + FE | SSD §11 |

---

## Agent execution plan

- **Critical path:** 1 → 3 → 5 → 6/7 → 12 → 16 → 24 → 25 → 28 → 32.
- **Parallel lanes:**
  - **FE lane:** after MEP-1, the frontend lane runs 8 → 9 → 11/14/15 → 19 → 30/31 → 34–37 against the generated client. It can mock endpoints until the BE lane delivers them.
  - **BE lanes:** after MEP-5, extraction (16–20) and pricing (21–23) run in parallel worktrees.
- **Per issue:** one delegated agent works in its own worktree and opens one PR. A review pass runs, then you merge.
