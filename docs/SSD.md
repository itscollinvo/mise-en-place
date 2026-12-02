# Mise en Place: System Design Document (SSD)

| | |
|---|---|
| **Status** | Draft v0.2 (MVP, $0 stack) |
| **Date** | 2026-11-30 |
| **Companion doc** | [PRD.md](./PRD.md) |
| **Scope** | MVP: video/URL/manual recipe import → budget-aware 7-dinner weekly plan with leftover reuse → grocery list export. US / USD / imperial. |

---

## 1. Overview & Architecture

Mise en Place is a mobile-first responsive web app. Users import recipes (mostly from short-form video links), set a weekly budget and diet profile, and get a 7-dinner plan. The plan varies cuisine, flavor, and texture, stays under budget, and deliberately reuses leftovers and shared ingredients. The output is a grocery list that is priced, has pantry items subtracted, and is grouped by store aisle.

### 1.1 Architecture diagram

```mermaid
flowchart LR
  subgraph Client
    U[Mobile / desktop browser]
  end

  subgraph Vercel
    W[apps/web<br/>Next.js 15 App Router]
  end

  subgraph "Oracle Cloud Always Free VM (Docker Compose)"
    A[apps/api<br/>FastAPI]
    K[apps/api worker<br/>extraction + planner jobs]
    L[llm: llama.cpp server<br/>Qwen2.5-3B-Instruct Q4_K_M]
  end

  subgraph Supabase
    AU[Auth<br/>JWT]
    DB[(Postgres<br/>+ RLS, pg_trgm)]
    ST[Storage<br/>recipe images only]
  end

  SRC[TikTok / Instagram /<br/>Facebook / YouTube]

  U --> W
  W -- "supabase-js (auth only)" --> AU
  W -- "REST + Bearer JWT<br/>(generated api-client)" --> A
  A -- "verify JWT (JWKS)" --> AU
  A -- "SQLAlchemy (service role)" --> DB
  K -- "jobs: SELECT … FOR UPDATE SKIP LOCKED" --> DB
  K -- "yt-dlp / transcript / faster-whisper" --> SRC
  A --> L
  K --> L
  A --> ST
```

### 1.2 Key decisions

| Decision | Choice | Rationale |
|---|---|---|
| Frontend | Next.js 15 (App Router, TS), Tailwind, shadcn/ui, TanStack Query | Mobile-first SSR/CSR, deploys to Vercel for free |
| Backend | FastAPI (Python 3.12), SQLAlchemy 2.0 (async), Alembic-free; migrations live in `supabase/migrations` | yt-dlp, faster-whisper, and OR-Tools are all native to Python |
| DB / Auth / Storage | Supabase (Postgres 15, Auth, Storage) | Free tier; RLS protects per-user sensitive data |
| Job queue | Postgres table `jobs` + `FOR UPDATE SKIP LOCKED` | No Redis, so the stack stays at $0 |
| LLM | Qwen2.5-3B-Instruct (Q4_K_M GGUF) served by llama.cpp on the VM, with JSON-schema constrained output | No API spend. Fast enough on 4 CPU cores, and benchmarked before launch (§9.1) |
| Planner | OR-Tools CP-SAT (hard constraints) + the local LLM (notes and explanation) | Deterministic, testable budget math |
| Contract | OpenAPI → `packages/api-client` (openapi-typescript + openapi-fetch) | Clean backend/frontend agent boundary |
| Hosting | Vercel Hobby (web), Oracle Cloud Always Free VM (API, worker, LLM), Supabase Free (DB, auth, storage), GitHub Actions (CI/CD) | Every piece is free. The deploy pipeline is in §10.6. |

**Schema migrations:** `supabase/migrations/*.sql` is the single source of truth, applied with the Supabase CLI. SQLAlchemy models mirror it, and a CI test diffs the models against the DB. There is no Alembic, which avoids two migration systems.

---

## 2. Monorepo Layout

```
mise-en-place/
├─ apps/
│  ├─ web/                      # Next.js 15 (owner: FRONTEND agent, Haiku)
│  │  ├─ app/                   # routes (see §8)
│  │  ├─ components/            # ui/ (shadcn), feature components
│  │  ├─ lib/                   # api.ts (client instance), supabase.ts, format.ts
│  │  ├─ styles/                # globals.css, tokens
│  │  └─ tests/                 # vitest unit + playwright e2e
│  └─ api/                      # FastAPI + worker (owner: BACKEND agent, Sonnet)
│     ├─ pyproject.toml         # uv-managed
│     ├─ src/mise/
│     │  ├─ main.py             # FastAPI app factory
│     │  ├─ worker.py           # job loop entrypoint: `python -m mise.worker`
│     │  ├─ config.py           # pydantic-settings
│     │  ├─ auth.py             # Supabase JWT verification dependency
│     │  ├─ db/                 # engine, session, models.py
│     │  ├─ routers/            # profile, pantry, recipes, jobs, plans, grocery, prices
│     │  ├─ schemas/            # pydantic request/response models
│     │  ├─ extraction/         # tiers.py, ytdlp.py, transcript.py, whisper.py, structurer.py, canonicalize.py
│     │  ├─ pricing/            # provider.py (PriceProvider), llm_provider.py, packages.py
│     │  ├─ planner/            # pool.py, model.py (CP-SAT), greedy.py, explain.py
│     │  ├─ llm/                # client.py, prompts/, schemas (tool defs), budget.py
│     │  └─ jobs/               # queue.py, handlers.py
│     └─ tests/                 # pytest; fixtures/ytdlp/*.json, fixtures/transcripts/*
├─ packages/
│  └─ api-client/               # GENERATED (owner: BACKEND agent regenerates; frontend consumes)
│     ├─ openapi.json           # exported from FastAPI
│     ├─ src/schema.d.ts        # openapi-typescript output
│     └─ src/index.ts           # createClient() wrapper around openapi-fetch
├─ supabase/                    # owner: BACKEND agent
│  ├─ config.toml
│  ├─ migrations/               # 0001_init.sql, 0002_rls.sql, …
│  └─ seed.sql                  # canonical ingredients (~400), package sizes, demo user data
├─ docs/                        # PRD.md, SSD.md, BACKLOG.md, adr/
├─ .github/workflows/           # ci.yml, codegen-check.yml
├─ docker-compose.yml           # local api + worker (Supabase via `supabase start`)
├─ pnpm-workspace.yaml
└─ package.json                 # root scripts: dev, lint, typecheck, test, gen:api
```

### 2.1 Ownership & contract rules

| Dir | Owner | Rule |
|---|---|---|
| `apps/api/**`, `supabase/**` | Backend agent (Sonnet) | Any endpoint change must run `pnpm gen:api` and commit the regenerated client in the **same PR** |
| `packages/api-client/**` | Generated by backend | Never hand-edited. CI (`codegen-check.yml`) fails if it is stale |
| `apps/web/**` | Frontend agent (Haiku) | Calls the API only through `@mise/api-client`. Never queries Supabase tables directly (auth only) |
| `docs/**` | Planner (Opus) | The SSD/PRD are updated when a design decision changes |

`pnpm gen:api` runs `uv run python -m mise.export_openapi > packages/api-client/openapi.json && openapi-typescript … -o src/schema.d.ts`.

---

## 3. Data Model

All tables live in the `public` schema. PKs are `uuid default gen_random_uuid()`. Timestamps are `timestamptz default now()`. **Money is always `integer` cents.** Quantities are `numeric(10,3)`.

### 3.1 Enums

```sql
create type source_type   as enum ('video','url','manual','ai');
create type platform      as enum ('tiktok','instagram','facebook','youtube','web','other');
create type job_status    as enum ('queued','fetching_metadata','transcribing','structuring','needs_input','succeeded','failed','cancelled');
create type job_kind      as enum ('extract_recipe','generate_plan','estimate_prices');
create type price_source  as enum ('llm','user','kroger');
create type plan_status   as enum ('draft','generating','ready','active','archived','infeasible');
create type unit_kind     as enum ('mass','volume','count');
create type ingredient_category as enum ('produce','meat_seafood','dairy_eggs','bakery','pantry_dry','canned_jarred','spices','frozen','condiments','beverages','other');
```

### 3.2 Tables

**profiles**: 1:1 with `auth.users`
| column | type | notes |
|---|---|---|
| id | uuid PK | = `auth.users.id` |
| display_name | text | |
| household_size | smallint | 1–12, default 2 |
| zip | char(5) | **ZIP only, never GPS.** `zip3` is derived |
| zip3 | char(3) | generated: `left(zip,3)` |
| diet | text[] | e.g. `{vegetarian, pescatarian, halal, kosher, gluten_free, dairy_free}` |
| allergies | text[] | canonical allergen keys (`peanut, tree_nut, shellfish, fish, egg, milk, soy, wheat, sesame`). **Sensitive: never logged** |
| dislikes | uuid[] | canonical ingredient ids |
| cuisine_prefs | jsonb | `{"liked":["thai","mexican"],"avoid":["…"]}` |
| weekly_budget_cents | integer | > 0 |
| max_cook_minutes | smallint | nullable |
| units | text | `'imperial'` (MVP fixed) |
| onboarded_at | timestamptz | |

**ingredients**: canonical catalog (global, read-only to users)
| column | type | notes |
|---|---|---|
| id | uuid PK | |
| name | text unique | singular, lowercase: `"yellow onion"` |
| aliases | text[] | `{"onion","brown onion"}` |
| category | ingredient_category | grocery aisle grouping |
| default_unit | text | `lb`, `oz`, `fl oz`, `cup`, `each`, `bunch` |
| unit_kind | unit_kind | |
| grams_per_unit | numeric | conversion for count/volume → mass when known |
| package_size | numeric | typical purchasable size in default_unit (e.g. 1 bunch, 3 lb bag) |
| package_unit | text | |
| allergens | text[] | allergen keys this ingredient contains |
| shelf_life_days | smallint | used by shared-ingredient scoring |
| is_staple | boolean | salt, oil, etc. (cost-amortized, assumed in pantry) |
| search | tsvector / trigram idx | `gin (name gin_trgm_ops)` + aliases |

**pantry_items**
| column | type | notes |
|---|---|---|
| id | uuid PK | |
| user_id | uuid FK → profiles | |
| ingredient_id | uuid FK → ingredients | |
| qty | numeric(10,3) | nullable = "have some" (treated as covering one recipe's need) |
| unit | text | |
| expires_on | date | nullable (Phase 1.5: prioritization) |
| updated_at | timestamptz | |
| unique (user_id, ingredient_id) | | |

**recipes**
| column | type | notes |
|---|---|---|
| id | uuid PK | |
| user_id | uuid FK | owner (AI-fill recipes are owned by the requesting user) |
| title | text | |
| source_type | source_type | |
| source_url | text | nullable |
| source_url_hash | char(64) | sha256 of the normalized URL; indexed |
| platform | platform | |
| author_handle | text | creator credit |
| servings | smallint | |
| cuisine | text | controlled vocab (≈30 values, e.g. `mexican, thai, italian, korean, american, indian, mediterranean, japanese, chinese, vietnamese, french, middle_eastern…`) |
| flavor_tags | text[] | `{spicy, savory, sweet, tangy, smoky, herby, umami, rich, fresh}` |
| texture_tags | text[] | `{crispy, creamy, crunchy, tender, saucy, chewy, soupy, charred}` |
| cook_minutes | smallint | total time |
| yields_leftovers | boolean | designed to be cooked in a larger batch |
| leftover_servings | smallint | extra servings produced when batch-cooked |
| leftover_base_tag | text | e.g. `roast_chicken`, `rice`, `braised_pork`. Matched by transformation recipes |
| consumes_leftover_tag | text | nullable. Marks a transformation recipe (e.g. tacos consume `roast_chicken`) |
| image_path | text | Supabase Storage path (thumbnail URL only. No video stored) |
| extraction_confidence | real | 0–1 |
| notes | text | |
| est_cost_cents | integer | cached, recomputed on price change |
| created_at / updated_at | timestamptz | |

**recipe_ingredients**
| column | type | notes |
|---|---|---|
| id | uuid PK | |
| recipe_id | uuid FK (cascade) | |
| ingredient_id | uuid FK → ingredients | nullable when unmatched (`raw_text` kept) |
| raw_text | text | `"2 cloves garlic, minced"` |
| qty | numeric(10,3) | |
| unit | text | |
| prep_note | text | `minced` |
| optional | boolean | |
| position | smallint | |

**recipe_steps**: `id, recipe_id FK, position smallint, text text, timer_seconds int null`

**extraction_jobs** (the generic queue table is `jobs`; extraction details live here)
| column | type | notes |
|---|---|---|
| id | uuid PK | |
| user_id | uuid FK | |
| source_url | text | |
| source_url_hash | char(64) | cache key |
| platform | platform | |
| status | job_status | |
| tier_reached | smallint | 1, 2, or 3 |
| model_used | text | `qwen2.5-3b-instruct-q4km`, or `cache` / `seed` for non-LLM results |
| confidence | real | |
| raw_metadata | jsonb | trimmed yt-dlp JSON (title, description, uploader, duration, thumbnail) |
| transcript | text | nullable |
| user_text | text | tier-3 pasted text |
| draft | jsonb | structured recipe awaiting user confirmation |
| recipe_id | uuid FK | set on success |
| error_code | text | `UNSUPPORTED_URL, PRIVATE_VIDEO, RATE_LIMITED, NOT_A_RECIPE, TIMEOUT, …` |
| error | text | user-safe message |
| created_at / updated_at / finished_at | timestamptz | |

**jobs**: generic queue
| column | type | notes |
|---|---|---|
| id | uuid PK | |
| kind | job_kind | |
| ref_id | uuid | extraction_jobs.id / meal_plans.id |
| user_id | uuid | |
| run_after | timestamptz | default now() (backoff) |
| attempts | smallint | max 3 |
| locked_at | timestamptz | |
| locked_by | text | worker id |
| done | boolean | |
| index | `(done, run_after) where not done` | |

**price_estimates**: shared regional cache (not user-owned)
| column | type | notes |
|---|---|---|
| id | uuid PK | |
| ingredient_id | uuid FK | |
| region | char(3) | zip3 (`'000'` = national fallback) |
| unit | text | the unit the price is quoted per (= ingredient.package_unit) |
| unit_price_cents | integer | price per `unit` |
| package_price_cents | integer | price of one typical package |
| source | price_source | `llm` (MVP), `kroger` (Phase 2) |
| confidence | real | |
| fetched_at | timestamptz | |
| expires_at | timestamptz | TTL: llm = 30 days, kroger = 1 day |
| unique (ingredient_id, region, source) | | |

**user_price_overrides**
| column | type | notes |
|---|---|---|
| id | uuid PK | |
| user_id | uuid FK | |
| ingredient_id | uuid FK | |
| package_price_cents | integer | |
| package_size / package_unit | numeric / text | what the user actually buys |
| store_label | text | free text, e.g. "Aldi" |
| updated_at | timestamptz | |
| unique (user_id, ingredient_id) | | |

**meal_plans**
| column | type | notes |
|---|---|---|
| id | uuid PK | |
| user_id | uuid FK | |
| week_start | date | Monday |
| budget_cents | integer | snapshot of the profile budget |
| total_est_cents | integer | grocery total after pantry and package rounding |
| status | plan_status | |
| solver | text | `cpsat` / `greedy` |
| relaxed_constraints | text[] | populated when the plan was produced under relaxation |
| explanation | text | LLM-written summary |
| variety_score | real | |
| unique (user_id, week_start) where status in ('ready','active') | | |

**plan_meals**
| column | type | notes |
|---|---|---|
| id | uuid PK | |
| plan_id | uuid FK (cascade) | |
| day | smallint | 0 = Mon … 6 = Sun |
| slot | text | `'dinner'` (MVP) |
| recipe_id | uuid FK | |
| servings | smallint | = household_size (× batch multiplier for leftover producers) |
| is_leftover_of | uuid FK → plan_meals | nullable. The source meal whose leftovers this meal reuses |
| transformation_note | text | e.g. "Shred Monday's chicken, crisp in a pan with cumin and lime" |
| est_cost_cents | integer | marginal cost attributed to this meal |
| locked | boolean | user-pinned. Kept on regenerate |
| unique (plan_id, day, slot) | | |

**grocery_lists**: `id, user_id, plan_id FK unique, total_est_cents int, share_token text unique null, share_expires_at timestamptz null, created_at`

**grocery_items**
| column | type | notes |
|---|---|---|
| id | uuid PK | |
| list_id | uuid FK (cascade) | |
| ingredient_id | uuid FK | nullable for unmatched raw items |
| display_name | text | |
| qty | numeric(10,3) | the **purchase** qty (package-rounded) |
| unit | text | |
| needed_qty | numeric(10,3) | the sum required by recipes |
| est_cost_cents | integer | |
| category | ingredient_category | for aisle grouping |
| in_pantry | boolean | covered by pantry → $0, shown struck through |
| checked | boolean | |
| used_by | uuid[] | plan_meal ids (for "used in Mon, Wed, Fri") |

**usage_counters**: rate limits and cost tracking: `user_id, day date, imports int, llm_input_tokens int, llm_output_tokens int, PK(user_id, day)`

### 3.3 ER diagram

```mermaid
erDiagram
  profiles ||--o{ pantry_items : has
  profiles ||--o{ recipes : owns
  profiles ||--o{ extraction_jobs : submits
  profiles ||--o{ meal_plans : has
  profiles ||--o{ user_price_overrides : sets
  ingredients ||--o{ pantry_items : ""
  ingredients ||--o{ recipe_ingredients : ""
  ingredients ||--o{ price_estimates : ""
  ingredients ||--o{ user_price_overrides : ""
  ingredients ||--o{ grocery_items : ""
  recipes ||--o{ recipe_ingredients : contains
  recipes ||--o{ recipe_steps : contains
  recipes ||--o{ plan_meals : scheduled_as
  extraction_jobs |o--o| recipes : produces
  meal_plans ||--|{ plan_meals : contains
  plan_meals |o--o| plan_meals : is_leftover_of
  meal_plans ||--|| grocery_lists : generates
  grocery_lists ||--|{ grocery_items : contains
```

### 3.4 Row Level Security

- RLS is **enabled on every table**.
- **User-owned tables** (`profiles`, `pantry_items`, `recipes`, `recipe_ingredients`, `recipe_steps`, `extraction_jobs`, `user_price_overrides`, `meal_plans`, `plan_meals`, `grocery_lists`, `grocery_items`, `usage_counters`) get policies like `using (user_id = auth.uid()) with check (user_id = auth.uid())`. Child tables check ownership through their parent (`exists (select 1 from recipes r where r.id = recipe_id and r.user_id = auth.uid())`).
- **Global read-only tables** (`ingredients`, `price_estimates`) allow `select` to `authenticated`. Writes come only from the service role.
- `jobs` is service role only.
- FastAPI connects with the service role for performance and filters every query by `user_id` from the verified JWT through a repository layer. RLS is defense in depth in case the web app ever queries directly.
- Shared grocery lists are served by `GET /share/{token}` on the API (service role, token lookup, expiry enforced). There is no anonymous RLS policy.

---

## 4. Video Extraction Pipeline

### 4.1 Flow

```mermaid
stateDiagram-v2
  [*] --> queued: POST /recipes/import
  queued --> fetching_metadata: worker claims job
  fetching_metadata --> structuring: caption/desc/YT transcript has text
  fetching_metadata --> transcribing: text too thin (no ingredients signal)
  fetching_metadata --> needs_input: private / unsupported / blocked
  structuring --> succeeded: complete && confidence ≥ 0.75
  structuring --> transcribing: incomplete && tier < 2 && audio available
  structuring --> needs_input: incomplete after tier 2
  transcribing --> structuring
  transcribing --> needs_input: download/transcribe failed
  needs_input --> structuring: POST /jobs/{id}/text (tier 3)
  succeeded --> [*]
  needs_input --> cancelled: user cancels / 7-day expiry
  fetching_metadata --> failed: attempts exhausted
  transcribing --> failed: attempts exhausted
```

"Succeeded" means a **draft** was produced. The recipe row is created only when the user confirms or edits it in the review screen (`POST /jobs/{id}/confirm`). One exception: if `confidence ≥ 0.9` and `is_recipe_complete`, the draft is auto-saved and still shown for review.

### 4.2 Pre-flight

1. **Normalize the URL**: lowercase the host, strip tracking params (`utm_*`, `igsh`, `si`, `_r`, `is_from_webapp`), resolve short links (`vm.tiktok.com`, `youtu.be`, `fb.watch`) with a HEAD request (max 3 redirects), and canonicalize to the platform's video ID.
2. Detect the `platform` from the host. Non-video URLs (recipe blogs) go to `source_type='url'`: fetch the HTML and parse JSON-LD `schema.org/Recipe` if present (free and high quality), otherwise send the readable text to the structurer.
3. **Cache:** `sha256(normalized_url)`. If any user has a succeeded extraction with this hash in the last 90 days, copy its `draft` (zero LLM cost). Drafts contain only recipe facts, no personal data.
4. **Rate limit:** at most `IMPORTS_PER_DAY` (default 15) imports per user per day, counted in `usage_counters`. A cache hit does not count against the limit.

### 4.3 Tiers

| Tier | What | Tooling | Timeout |
|---|---|---|---|
| 1a | Metadata: title, description/caption, uploader, duration, thumbnail, chapters | `yt-dlp --skip-download --dump-json --no-playlist` (Python API: `YoutubeDL({'skip_download':True}).extract_info`) | 20 s |
| 1b | YouTube captions | `youtube-transcript-api` (manual > auto captions, `en`) | 10 s |
| 2 | Audio → speech-to-text | `yt-dlp -f bestaudio --max-filesize 30M` to a temp dir → `ffmpeg -ac 1 -ar 16000` wav → `faster-whisper` model `base`, `compute_type=int8`, `beam_size=1`, `vad_filter=True`. Videos longer than 15 min are rejected from tier 2 | 180 s total |
| 3 | User-provided text | The user pastes a caption or comment, or types the recipe | n/a |

**Thin-text heuristic** (decides whether tier 1 is enough before spending an LLM call): the text passes if it has ≥ 3 lines matching a quantity+unit regex (`\d+(\.\d+)?\s*(cup|tbsp|tsp|g|oz|lb|ml|clove|can)`) **or** an "Ingredients" header. Otherwise skip straight to tier 2 (if the duration ≤ 15 min) while still passing the caption along as context.

**Structuring:** the same structurer runs at every tier, with input `{platform, title, caption, transcript?, user_text?}`.
- Model: Qwen2.5-3B-Instruct via llama.cpp's OpenAI-compatible `/v1/chat/completions`. The request sends `response_format: json_schema` with the `save_recipe` schema below, so the output is always valid JSON. The fixed system prompt comes first, so the server reuses its KV cache across calls.
- If `confidence < 0.6`, mark the draft `needs_input` (tier 3) instead of re-running on a bigger model. A 7B fallback is kept only if the eval set misses its target (§9.1).
- If `is_recipe_complete=false` and tier < 2, escalate to tier 2. If it's still incomplete after tier 2, go to `needs_input` with the partial draft pre-filled for editing.
- `is_recipe=false` → `NOT_A_RECIPE` error with a friendly message.

```jsonc
// save_recipe tool input schema (abridged)
{
  "is_recipe": true,
  "is_recipe_complete": true,          // has ingredient list with quantities + method
  "confidence": 0.0,                   // 0–1 self-assessed
  "missing": ["quantities"],           // what's missing if incomplete
  "title": "Crispy Gochujang Chicken Thighs",
  "servings": 4,
  "cook_minutes": 35,
  "cuisine": "korean",                 // enum from controlled vocab
  "flavor_tags": ["spicy","sweet","umami"],
  "texture_tags": ["crispy","saucy"],
  "yields_leftovers": true,
  "leftover_base_tag": "roast_chicken",  // nullable
  "consumes_leftover_tag": null,
  "ingredients": [
    {"raw_text":"1.5 lb boneless chicken thighs","name":"chicken thigh, boneless","qty":1.5,"unit":"lb","prep_note":null,"optional":false}
  ],
  "steps": [{"text":"…","timer_seconds":null}]
}
```

### 4.4 Ingredient canonicalization

For each extracted ingredient `name`:
1. **Exact or alias match** on `ingredients.name` / `aliases` (lowercased, singularized with `inflect`).
2. **Trigram match:** `select id, similarity(name, :q) s from ingredients where name % :q order by s desc limit 5`. Accept if the top result has `s ≥ 0.55` and leads the runner-up by ≥ 0.1.
3. **LLM disambiguation** (batched, one local LLM call per recipe for all unresolved items): give the model the top 5 candidates per item and have it pick a candidate or `"new"`.
4. `"new"`: insert into `ingredients` with LLM-supplied `category`, `default_unit`, `allergens`, `package_size`, and `is_staple`. Flag it `needs_review` for admin. Never leave allergens unset; default to an empty array only when the model is confident.
5. Convert units to the ingredient's `default_unit` via `pint` (with a custom registry for `clove`, `bunch`, `can`, `pinch`→staple).

### 4.5 Worker & queue

```sql
-- claim one job
update jobs set locked_at = now(), locked_by = :wid, attempts = attempts + 1
where id = (
  select id from jobs
  where not done and run_after <= now()
    and (locked_at is null or locked_at < now() - interval '5 minutes')  -- reclaim stuck
  order by run_after
  for update skip locked
  limit 1
) returning *;
```
- The worker polls every 1 s when idle, using `LISTEN jobs_new` / `pg_notify` to wake early. Concurrency is 2 per worker process; whisper runs in a thread pool of size 1.
- Retries use exponential backoff (`run_after = now() + 2^attempts * 10s`) for transient errors (network, 429, 5xx). Permanent errors (private video, unsupported) don't retry.
- Each phase updates `extraction_jobs.status`, which the client polls.

### 4.6 ToS & data-handling notes

- The app is for personal recipe saving. It stores only **derived recipe facts**, the source URL, creator handle, and the thumbnail URL (hot-linked, or downloaded to Storage only when the platform permits). **Video and audio are never persisted.** Audio goes to a `tempfile.TemporaryDirectory()` and is deleted in `finally`.
- Every recipe card attributes the creator and links back to the source.
- No login cookies are used with yt-dlp. If a platform blocks anonymous access (Instagram often does), the job degrades to tier 3 with the message "Paste the caption here." Platform-specific bypasses are a non-goal.
- yt-dlp is pinned and auto-bumped weekly by Dependabot, because extractors break often.

---

## 5. Pricing

### 5.1 PriceProvider interface

```python
class PriceQuote(BaseModel):
    ingredient_id: UUID
    package_size: Decimal; package_unit: str
    package_price_cents: int
    unit_price_cents: int          # per package_unit
    source: Literal["llm","user","kroger"]
    confidence: float

class PriceProvider(Protocol):
    async def quote(self, ingredient_ids: list[UUID], region: str) -> dict[UUID, PriceQuote]: ...

class PriceService:
    """Resolution order: user override → fresh cache (price_estimates, not expired)
       → provider (LLMPriceProvider in MVP) → national fallback ('000')."""
```

### 5.2 LLMPriceProvider (MVP)

- Batch up to 20 ingredients per call to the local LLM, with a JSON-schema `price_ingredients` output. The 3B model knows little about current prices, so its estimates are shown as "≈" with low confidence, and seeded prices always take precedence. Input: zip3, the current month/year, and for each ingredient its name, package size, and unit. Output: `package_price_cents`, `confidence`. The prompt asks for typical **mid-tier US supermarket** prices in that region, not sale or premium prices.
- Results are written to `price_estimates` with `expires_at = now() + 30 days`.
- A **seed** of national (`'000'`) estimates for all ~400 seed ingredients ships in `seed.sql`, so a new user's first plan needs zero pricing calls.
- A background job `estimate_prices` warms the region cache the first time a user with a new zip3 onboards.

### 5.3 Package-size rounding (purchase cost)

The cost of a plan is the cost of **what you'd buy**, not the sum of each recipe's fractional ingredient cost:

```
for each ingredient i in plan:
    need_i   = Σ recipe qty (converted to package_unit), scaled to plan servings
    have_i   = pantry qty (converted)   # null qty ⇒ covers need fully
    buy_i    = max(0, need_i − have_i)
    pkgs_i   = ceil(buy_i / package_size_i)            # staples: 0, amortized
    cost_i   = pkgs_i × package_price_i
    waste_i  = pkgs_i × package_size_i − buy_i         # leftover after the week
plan_cost  = Σ cost_i + staples_allowance_cents (default $3/week)
```
`waste_i` drives the **shared-ingredient** objective (§6). A plan that opens a cilantro bunch on Monday is rewarded for using it again on Wednesday, because the marginal cost is 0 until the package runs out.

Per-meal `est_cost_cents` (for display) = Σ over the meal's ingredients of `cost_i × (meal's share of need_i)`.

---

## 6. Planner (Hybrid)

### 6.1 Pipeline

```
1. Load profile + pantry + prices
2. Build candidate pool  (§6.2)
3. If |pool| < 12 or cuisine coverage < 4 → AI-fill (§6.3)
4. Precompute per-recipe: ingredient vector, cost per serving, tags
5. Precompute leftover pairs (producer → transformer)
6. Solve CP-SAT (§6.4), time limit 5 s
7. If INFEASIBLE → relaxation ladder; if still infeasible → greedy (§6.5)
8. Persist meal_plans/plan_meals, build grocery list (§5.3)
9. Local LLM: transformation notes + plan explanation (§6.6)
```
Plan generation runs as a `generate_plan` job (it can exceed 3–10 s because of AI-fill). The client polls `GET /plans/{id}` until the status is `ready`.

### 6.2 Candidate pool & hard filters

- Recipes owned by the user, plus AI-fill recipes generated for them.
- **Allergy hard filter:** exclude any recipe where any `recipe_ingredients.ingredient_id → ingredients.allergens ∩ profile.allergies ≠ ∅`, **or** any recipe that has unmatched `raw_text` ingredients while the user has allergies (unknown = unsafe). The UI shows the disclaimer: *"Allergy filtering depends on extracted ingredients. Always verify labels."*
- **Diet filter:** a recipe is compatible if every ingredient's category and flags satisfy the diet (rules table in `planner/diet.py`, e.g. vegetarian excludes `meat_seafood`).
- Remove recipes containing disliked ingredients and those where `cook_minutes > max_cook_minutes`.
- Locked `plan_meals` (on regenerate) are fixed assignments.

### 6.3 AI-fill

The local LLM (JSON-schema tool `propose_recipes`) gets the remaining budget per dinner, the pool's cuisine and texture histogram (to fill gaps), the pantry ingredients to use, the allergies and diet as **hard constraints in the prompt**, and the leftover producers in the pool (so it can propose matching transformers). It returns 6–10 recipes in the `save_recipe` schema with `source_type='ai'`. These go through canonicalization **and the same allergy filter** (the LLM output is never trusted for safety). They're saved to the user's library tagged "AI suggestion" so the user can delete them.

### 6.4 CP-SAT formulation

**Sets:** days `D = {0..6}`, candidate recipes `R`, ingredients `I`, leftover pairs `P ⊆ R×R` (where `p.leftover_base_tag = t.consumes_leftover_tag`).

**Decision variables**
- `x[d,r] ∈ {0,1}`: recipe r is cooked fresh on day d
- `y[d,p,t] ∈ {0,1}`: day d+1 is transformer t, using leftovers of producer p cooked on day d
- `pkgs[i] ∈ ℤ≥0`: packages of ingredient i bought
- `cuis[d,c] ∈ {0,1}`: day d's cuisine is c (channelled from x and y)

**Constraints**
```
(1) one dinner per day:       Σ_r x[d,r] + Σ_{p,t} y[d-1,p,t] = 1          ∀d
(2) recipe used ≤ 1×/week:    Σ_d x[d,r] + Σ_d y[d,·,r] ≤ 1                  ∀r
(3) leftover link:            y[d,p,t] ≤ x[d,p]                              ∀d<6
    (the producer is cooked at batch size household_size + leftover_servings)
(4) package purchase:         pkgs[i]·pkg_size[i] ≥ Σ_{d,r} qty[r,i]·scale[r]·(x[d,r]+Σy…) − pantry[i]
(5) budget:                   Σ_i pkgs[i]·pkg_price[i] + staples ≤ budget_cents
(6) no consecutive cuisine:   cuis[d,c] + cuis[d+1,c] ≤ 1                    ∀d<6,c
    (a leftover transformer counts as its own cuisine, so roast chicken (american) → tacos (mexican) is valid)
(7) diversity minimums:       |distinct cuisines| ≥ min(4, |cuisines in pool|)
                              each texture group {crispy/crunchy, creamy/saucy/soupy, tender/chewy} appears ≥ 1×
                              ≥ 3 distinct primary flavor tags across the week
(8) leftover chain cap:       ≥ 1 leftover pair if any feasible pair exists (soft, see objective);
                              no transformer on day d+1 if the producer is not on day d
```
Quantities are integers (cents, and qty × 1000 milli-units) because CP-SAT is integer-only.

**Objective** (maximize; weights in `planner/weights.py`, tunable):
```
  W_var  · variety_score            (distinct cuisines + texture groups + flavor tags)
+ W_lo   · Σ y                      (leftover reuse)
+ W_share· Σ_i used_share[i]        (ingredients used by ≥ 2 meals, weighted by perishability)
+ W_pan  · pantry_units_used
− W_cost · total_cost_cents / 100
− W_waste· Σ_i waste[i]·perishable[i]
+ W_pref · Σ liked-cuisine hits
```
Default weights: `var=10, lo=8, share=4, pan=3, cost=1, waste=2, pref=2`. The solver gets a 5 s limit with `num_workers=4`. FEASIBLE is accepted when OPTIMAL isn't reached.

**Relaxation ladder** (on INFEASIBLE; each step is recorded in `meal_plans.relaxed_constraints`):
1. Drop the texture-group minimum → 2. Reduce distinct cuisines to 3 → 3. Allow the same cuisine on consecutive days once → 4. Trigger AI-fill again with a cheaper target (if not already done) → 5. **Budget is never relaxed silently.** If the budget is still infeasible, return `status='infeasible'` with `min_feasible_budget_cents` (from re-solving with the budget as the objective) so the UI can say: *"The cheapest plan that meets your rules is $X. Raise your budget or loosen variety?"*

### 6.5 Greedy fallback

Used if OR-Tools errors out or times out with no solution. For day 0..6: score each remaining recipe = `variety_gain + leftover_bonus(prev day) + shared_ingredient_bonus − marginal_cost`, take the argmax that keeps `running_cost + remaining_days × cheapest_per_day ≤ budget`, and skip any recipe with the previous day's cuisine. Mark `solver='greedy'`.

### 6.6 LLM post-processing

A single local LLM call takes the 7 meals, the leftover links, and the shared ingredients, and returns:
- `transformation_note` for each leftover meal (≤ 2 sentences: how to repurpose the producer's leftovers)
- `explanation` (≤ 120 words): why this week works, the budget headroom, and the variety highlights
Failure here is non-fatal. Templated fallback text is used instead.

### 6.7 Plan edits

- **Swap meal** (`POST /plans/{id}/meals/{meal_id}/swap`): re-solve with every other day locked. Return the top 3 alternatives that keep the plan feasible.
- **Regenerate day / whole plan:** re-solve with the user's `locked` meals fixed.
- Breaking a leftover link (swapping out the producer) also re-solves the dependent day.

---

## 7. API

Base URL: `/v1`. JSON throughout. Errors use the shape `{"error":{"code":"…","message":"…"}}`. Auth: `Authorization: Bearer <supabase access token>`. FastAPI dependency `current_user` verifies the JWT against Supabase JWKS (`/auth/v1/.well-known/jwks.json`, cached 10 min), checks `aud='authenticated'`, and extracts `sub`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Liveness (no auth) |
| GET | `/me` | Current profile (creates an empty profile on first call) |
| PUT | `/me` | Update profile (budget, household, zip, diet, allergies, dislikes, cuisine prefs) |
| POST | `/me/onboarding` | Complete onboarding in one call; triggers regional price warm-up |
| DELETE | `/me` | Delete account + all data |
| GET | `/ingredients/search?q=` | Canonical ingredient autocomplete (trigram) |
| GET | `/pantry` | List pantry items |
| POST | `/pantry` | Add/upsert item(s) (bulk array) |
| PATCH | `/pantry/{id}` | Update qty/expiry |
| DELETE | `/pantry/{id}` | Remove |
| GET | `/recipes?cuisine=&q=&source_type=&cursor=` | Library list (paginated) |
| POST | `/recipes` | Create manual recipe |
| GET | `/recipes/{id}` | Detail with ingredients, steps, est cost |
| PUT | `/recipes/{id}` | Full update (editor) |
| DELETE | `/recipes/{id}` | Delete |
| POST | `/recipes/import` | `{url}` → `202 {job_id}`; cache hit returns `200 {job_id, status:'succeeded'}` |
| POST | `/recipes/import/text` | `{text, source_url?}` → job directly at tier 3 |
| GET | `/jobs/{id}` | Job status, tier, draft, error |
| GET | `/jobs/{id}/events` | (optional) SSE stream of status changes |
| POST | `/jobs/{id}/text` | Provide tier-3 text for a `needs_input` job |
| POST | `/jobs/{id}/confirm` | Save draft (optionally edited) as recipe → `{recipe_id}` |
| DELETE | `/jobs/{id}` | Cancel |
| POST | `/plans` | `{week_start, budget_cents?}` → `202 {plan_id}` (generate) |
| GET | `/plans?week_start=` | List/find plans |
| GET | `/plans/{id}` | Plan with meals, leftover links, totals, explanation, status |
| POST | `/plans/{id}/regenerate` | Re-solve, keeping locked meals |
| PATCH | `/plans/{id}/meals/{meal_id}` | Lock/unlock, change servings |
| GET | `/plans/{id}/meals/{meal_id}/alternatives` | Top 3 feasible swaps |
| POST | `/plans/{id}/meals/{meal_id}/swap` | `{recipe_id}` → apply swap, re-solve dependents |
| POST | `/plans/{id}/activate` | Mark the plan as this week's active plan |
| GET | `/plans/{id}/grocery-list` | Items grouped by category, with totals |
| PATCH | `/grocery-items/{id}` | `{checked}` / qty override |
| GET | `/plans/{id}/grocery-list/export?format=text\|csv` | Download / copy |
| POST | `/plans/{id}/grocery-list/share` | Create share token (7-day expiry) → URL |
| DELETE | `/plans/{id}/grocery-list/share` | Revoke |
| GET | `/share/{token}` | Public read-only grocery list (no auth) |
| GET | `/prices?ingredient_ids=` | Resolved quotes for the user's region |
| PUT | `/prices/overrides/{ingredient_id}` | Set user price override |
| DELETE | `/prices/overrides/{ingredient_id}` | Remove override |

Pagination uses opaque cursors (`?cursor=&limit=`, default 20). All write endpoints are rate-limited per user (60/min) by a simple in-memory limiter; it moves to Postgres if multiple API instances are deployed.

---

## 8. Frontend

### 8.1 Routes (Next.js App Router)

| Route | Page | Notes |
|---|---|---|
| `/` | Landing | Value prop + sign in |
| `/login`, `/auth/callback` | Supabase Auth | Email magic link + Google OAuth |
| `/onboarding` | Stepper: budget → household size → diet & allergies → dislikes & cuisines → ZIP | Allergy disclaimer acknowledgment checkbox |
| `/plan` | **Home.** Current week view | 7 day cards (mobile: vertical list; ≥ md: 7-column grid). Leftover links drawn as a connector "↳ uses Monday's roast chicken". Budget meter. Lock/swap per card |
| `/plan/[weekStart]` | Specific week | |
| `/plan/[id]/grocery` | Grocery list | Grouped by aisle, checkboxes (optimistic), pantry items struck through, total vs budget, export/copy/share |
| `/library` | Recipe library | Search, cuisine chips, source filter |
| `/import` | Paste link | Big input, paste-from-clipboard button, progress stepper bound to job status (Fetching → Listening → Writing recipe), tier-3 textarea when `needs_input` |
| `/import/[jobId]/review` | Draft review/editor | Edit before save; low-confidence fields highlighted |
| `/recipes/[id]` | Recipe detail | Ingredients (with per-item est. cost), steps, source attribution card, tags |
| `/recipes/[id]/edit`, `/recipes/new` | Editor | Ingredient rows with canonical autocomplete |
| `/pantry` | Pantry | Quick-add chips for common staples |
| `/settings` | Profile, budget, diet, prices overrides, delete account | |
| `/share/[token]` | Public grocery list | No auth, read-only |

### 8.2 State & data

- `@mise/api-client`: `createClient({ baseUrl, getToken })` injects the Supabase access token.
- TanStack Query: query keys `['me']`, `['recipes', filters]`, `['recipe', id]`, `['job', id]`, `['plan', id]`, `['grocery', planId]`, `['pantry']`.
- Job polling: `refetchInterval` = 1.5 s while the status is non-terminal, then stop, and invalidate `['recipes']` on success.
- Plan generation is polled the same way.
- Optimistic updates for grocery checks and pantry edits.
- Forms use react-hook-form + zod. Schemas are derived from the generated types where practical.
- Server components are used only for static shells. Data-fetching pages are client components, since auth lives in the browser via supabase-js. Middleware redirects to `/onboarding` when `profile.onboarded_at` is null.

### 8.3 Design system: "warm editorial kitchen"

| Token | Light | Dark |
|---|---|---|
| `--background` | cream `#FBF7EF` | `#1A1814` |
| `--surface` | `#FFFFFF` | `#24211C` |
| `--foreground` | ink `#2A2520` | `#F2EDE3` |
| `--muted` | `#7A7063` | `#A89E90` |
| `--primary` | herb green `#3F6B4A` | `#7FAF88` |
| `--primary-foreground` | `#FBF7EF` | `#14201A` |
| `--accent` | tomato `#C8553D` | `#E07A62` |
| `--secondary` | saffron `#E2B04A` | `#E8C06B` |
| `--border` | `#E8E0D2` | `#3A352D` |

- Type: **Fraunces** (headings, optical size, weight 500–700) + **Inter** (body/UI), bundled with Fontsource.
- shadcn/ui components themed through CSS variables. Radius 12px on cards, 999px on chips.
- Cuisine chips use a soft tinted background. Texture and flavor tags are small outline pills with icons (lucide).
- Mobile-first: 16px gutters, bottom tab bar (`Plan · Library · Import · List`) under `md`, sidebar at `md+`. Touch targets ≥ 44px.
- Dark mode via `class` strategy, following the system preference with a manual toggle in settings.
- Accessibility: WCAG AA contrast on all token pairs, focus rings in `--primary`, and the budget meter has a text equivalent.
- The repo's `assets/icon.svg` is the app icon/favicon.

---

## 9. LLM Usage, Performance & Cost Controls ($0 stack)

| Call | Model | Freq (dev, ~5 active users) | ~In / Out tokens | Notes |
|---|---|---|---|---|
| Structure recipe (tier 1) | Qwen2.5-3B (local) | ~150/mo | 2.5k / 1.2k | Fixed prompt prefix reused via KV cache |
| Structure recipe (tier 2, transcript) | Qwen2.5-3B (local) | ~50/mo | 5k / 1.2k | Transcript truncated to 6k chars (keeps CPU prefill fast) |
| Escalation | none in MVP | 0 | — | A 7B model is kept only as a fallback (§9.1) |
| Canonicalize disambiguation | Qwen2.5-3B (local) | ~100/mo | 1.5k / 0.3k | Batched per recipe; skipped if all matched |
| Price estimate batch | Qwen2.5-3B (local) | ~20/mo | 2k / 1.5k | 20 ingredients/call; 30-day cache; seeded prices first |
| AI-fill proposals | Qwen2.5-3B (local) | ~20/mo | 3k / 4k | Only when pool is thin |
| Plan notes + explanation | Qwen2.5-3B (local) | ~40/mo | 1.5k / 0.6k | Non-fatal |

No per-token prices apply. The limits below are enforced in code: tokens per user per day, and seconds per job.

**Controls**
- The `llm/client.py` wrapper is the **only** path to the model. It records tokens in `usage_counters`, enforces `LLM_DAILY_TOKEN_CAP_PER_USER` (default 200k), and runs one LLM job at a time per worker so the VM's CPU isn't overloaded. Past the cap it degrades: imports go to tier 3/manual, and plans use templated notes.
- Stable prompt prefix, so the llama.cpp server reuses its KV cache (`cache_prompt: true`). Decoding is the bottleneck on CPU, so every output token is budgeted.
- URL-hash draft cache (§4.2), price cache (§5.2), and JSON-LD parsing for blog URLs (no LLM).
- `IMPORTS_PER_DAY=15`, `PLAN_GENERATIONS_PER_DAY=10` per user.
- `max_tokens` is set tightly per call (structure: 900, notes: 300).
- Tests never hit the API: `LLM_MODE=fixture` replays recorded responses.

**Hosting ($0):** Vercel Hobby for the web app (non-commercial use, which covers a portfolio project), Supabase Free for Postgres, Auth, and Storage, and one Oracle Cloud Always Free Ampere A1 VM (up to 4 OCPU and 24 GB RAM) for the API, the worker, and the llama.cpp server. They run with Docker Compose behind Caddy on a free DuckDNS hostname. Deploy steps are in §10.6.

### 9.1 Model choice and benchmark

**Pick: Qwen2.5-3B-Instruct (Q4_K_M GGUF), served by llama.cpp `llama-server`.** It is the smallest model class that reliably follows an extraction schema, and it fits in about 2.5 GB of RAM. It is much faster than a 7B model on 4 CPU cores, and speed matters more here than peak quality, because every import and plan waits on the model. This choice rests on model sizes and CPU limits, not on measurements. MEP-20 measures it before launch.

| Option | Why not (yet) |
|---|---|
| 1.5B | Fastest, but likely too weak for ingredient matching. Use it only as the speed fallback. |
| 7B | Better quality, but noticeably slower on this CPU. Use it only if the 3B model misses the quality target. |
| Hosted APIs | Paid, or quota-limited free tiers, which breaks the $0 rule. |

**Benchmark (MEP-20, before launch)** on 30 saved links:

| Metric | Target |
|---|---|
| Output is valid JSON | 100% (guaranteed by constrained decoding; verify) |
| Usable recipe without manual paste | ≥ 75% |
| Ingredient names match hand labels | ≥ 85% |
| Tier 1 time per import (p50, on the VM) | ≤ 60 s |
| Plan notes and explanation (p50) | ≤ 15 s |

**Decision rule:** choose the smallest model that meets every quality target within every time target.

**Server settings:** `--parallel 1`, a fixed system prompt prefix, JSON-schema output, and tight `max_tokens`. One job runs at a time.

---

## 10. Security, Privacy, Observability, Testing, CI

### 10.1 Security & privacy

- **Location:** only the 5-digit ZIP is stored; pricing uses zip3. The browser Geolocation API is **not** used in the MVP (Phase 2 store locator asks for ZIP too).
- **Allergies/diet** are sensitive health-adjacent data. They are excluded from logs via a structlog processor that redacts the keys `allergies, diet, dislikes`. They are never sent to analytics, and they're sent to the LLM only in planner/AI-fill prompts (needed). The model runs on our own VM, so prompts never leave our infrastructure. The privacy note in settings still discloses that the model processes this data.
- **Account deletion** (`DELETE /me`) cascades all user rows and removes the auth user via the admin API.
- **Secrets** stay server-side only: `SUPABASE_SERVICE_ROLE_KEY`, `LLM_BASE_URL` (the internal llama.cpp address; no API key is needed). The web app gets only `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY`, and `NEXT_PUBLIC_API_URL`.
- **SSRF protection** on import: only `http(s)` URLs are allowed. DNS is resolved, private/link-local IP ranges are rejected, redirects are capped, and responses are capped at 5 MB for HTML fetches.
- **Prompt-injection posture:** captions and transcripts are untrusted. They're sent as user content inside delimiters, the model can only call the forced output tool, and outputs are schema-validated and allergy-filtered server-side.
- CORS: only the web origin(s). Share tokens are 32-byte URL-safe random, revocable, and expire after 7 days.

### 10.2 Observability

- structlog JSON logs with `request_id`, `user_id` (uuid), `job_id`, `tier`, `model`, `tokens`, and `duration_ms`.
- Optional Sentry (free tier) for API, worker, and web, with PII scrubbing on.
- `/health` plus a worker heartbeat row (`worker_heartbeats`) and an admin query for queue depth and failure rate by `error_code` and platform. This is the early warning for yt-dlp breakage.

### 10.3 Testing strategy

| Layer | Tooling | What |
|---|---|---|
| Extraction | pytest + `tests/fixtures/ytdlp/{tiktok,instagram,youtube,facebook}_*.json`, recorded transcripts, recorded LLM responses | Tier routing, thin-text heuristic, URL normalization, state machine, error mapping. No network in CI |
| Canonicalization | pytest against seeded DB (testcontainers or `supabase start`) | Alias/trigram/new-ingredient paths, unit conversion |
| Pricing | pytest | Override precedence, TTL, package rounding math (property tests with hypothesis) |
| Planner | pytest | Golden scenarios: tight budget, allergy exclusion, leftover chain present, cuisine adjacency, infeasible → `min_feasible_budget_cents`, greedy fallback parity |
| API | pytest + httpx AsyncClient | Auth (forged/expired JWT rejected), RLS-equivalent ownership checks (user A can't read B) |
| Web unit | Vitest + Testing Library | Budget meter, grocery grouping, forms |
| Web e2e | Playwright (mobile viewport 390×844 + desktop) | Smoke: onboard → import (mock API) → generate plan → grocery list → share |

### 10.4 CI (GitHub Actions, `ci.yml`)

Runs on every PR and on every push to `master`, on GitHub's free Linux runners. The repo is public, so Actions minutes are unlimited on the free plan. A typical PR takes about 10 minutes of runner time.

| Job | Runs when | Steps | Target time |
|---|---|---|---|
| `changes` | every run | `dorny/paths-filter` decides which jobs run | < 30 s |
| `web` | `apps/web/**`, `packages/**` | `pnpm install` (cached) → eslint → `tsc --noEmit` → vitest → `next build` | 3 min |
| `api` | `apps/api/**`, `packages/**` | `uv sync --frozen` → `ruff check` → `ruff format --check` → `mypy --strict src` → pytest with `LLM_MODE=fixture` (no network) | 3 min |
| `codegen` | `apps/api/**`, `packages/api-client/**` | `pnpm gen:api` → `git diff --exit-code packages/api-client` | 2 min |
| `db` | `supabase/**` | `supabase start` (Docker) → `supabase db reset` → pgTAP RLS tests (`supabase test db`) | 6 min |
| `e2e` | pushes to `master`, or PRs labeled `e2e` | Playwright (390×844 and desktop) against `next build` and the API in fixture mode, with local Supabase | 8 min |
| `secrets` | every run | gitleaks | 30 s |

- **Dependabot** (free on private repos) opens version and security updates for npm, uv, and GitHub Actions.
- **CodeQL** is free for public repos. It runs as its own workflow, `codeql.yml`, added in MEP-2.
- **Branch protection:** `master` requires the CI jobs above to pass before a merge. Free for public repos.
- **Linear links:** the branch is named by Linear (`collinvo26/jyr-<n>-…`) and the PR title starts with the Linear ID, so Linear links the PR automatically.

### 10.5 Environments & secrets

| Env | Web | API/worker | DB |
|---|---|---|---|
| local | `pnpm dev` | `docker compose up api worker` (or `uv run`) | `supabase start` (local Docker) |
| preview | Vercel preview per PR | staging compose project on the same VM, started on demand | Supabase project `mise-staging` |
| prod | Vercel prod | compose project `mise` on the Oracle VM, behind Caddy | Supabase project `mise-prod` |

Secrets live in Vercel env, the VM's `.env` (never in git), and GitHub Actions secrets (deploy key and Supabase token). `.env.example` is committed in each app, and `.env*` is gitignored.

### 10.6 CD: deploy on merge to `master`

`deploy.yml` runs after `ci.yml` passes on `master`. A concurrency group (`prod-deploy`, `cancel-in-progress: false`) stops deploys from overlapping.

1. **Database:** `supabase db push` applies new migrations to `mise-prod`. It uses the `SUPABASE_ACCESS_TOKEN`, `SUPABASE_DB_PASSWORD`, and `SUPABASE_PROJECT_REF` secrets.
2. **API, worker, and LLM on the Oracle VM:** `appleboy/ssh-action` (open source) connects with a deploy key. It writes the current release to `.previous_sha`, then runs `git fetch && git reset --hard $GITHUB_SHA && docker compose up -d --build api worker llm`.
3. **Health check:** the job calls `GET /v1/health` through the public hostname. If the check fails, the VM resets to `.previous_sha` and the job fails.
4. **Web:** Vercel's GitHub integration deploys `master` to production. No workflow is needed.
5. **Keep-alive:** a weekly scheduled run calls the Supabase REST API, so the free project doesn't pause (R11).

**One-time host setup (free):**
- An Oracle Cloud Always Free Ampere A1 VM (up to 4 OCPU and 24 GB RAM across Always Free ARM instances), with Ubuntu, Docker, and Docker Compose.
- HTTPS through Caddy and Let's Encrypt, on a free DuckDNS subdomain. No paid domain is needed.
- Runtime secrets live in the VM's `.env`, which is never committed. GitHub holds only the deploy key and the Supabase token.
- Images are built on the VM, not pushed to GHCR. Private-package storage on the free plan is small (about 500 MB), and an API image with ffmpeg and Whisper may exceed it. Revisit if build times get in the way.
- Vercel Hobby is for non-commercial use, which covers a portfolio project.

---

## 11. Phase 2+ Hooks

### 11.1 Kroger (Phase 2)

- **OAuth2:** client credentials for product and location search. Authorization code with PKCE and the `cart.basic:write` scope for adding to the user's cart. Tokens go in `store_connections (user_id, provider, access_token_enc, refresh_token_enc, expires_at)`, encrypted with pgsodium / Supabase Vault.
- **Store locator:** `GET /locations?filter.zipCode.near={zip}` → the user picks a store, saved as `profiles.preferred_store_id`.
- **Product mapping:** `store_product_map (ingredient_id, provider, location_id, product_id, upc, size, price_cents, fetched_at)`. Kroger product search runs on the ingredient name, with the local LLM choosing the best match by size. The result is cached.
- **Pricing:** `KrogerPriceProvider` implements `PriceProvider`. `PriceService` resolution becomes user override → Kroger (if a store is selected, 1-day TTL) → LLM cache → national. **Nothing else changes.** The planner and grocery list consume `PriceQuote`.
- **Ordering:** `POST /plans/{id}/grocery-list/checkout?provider=kroger` adds mapped products to the user's Kroger cart (`PUT /cart/add`). The user completes pickup or delivery booking in Kroger's app or site, since the public API does not support placing orders.

### 11.2 Instacart (Phase 3)

The Instacart Developer Platform "shoppable list" API takes our grocery items and returns a hosted link where the user picks a retailer and checks out. It plugs in as a `CheckoutProvider` beside Kroger. It needs partner approval.

### 11.3 Other deferred items

Configurable meals (breakfast/lunch), multi-week planning, expiring-pantry prioritization, PWA share target (share a TikTok straight into the app), metric units, multi-region currency, nutrition estimates.

---

## 12. Open Risks & Mitigations

| # | Risk | Likelihood / Impact | Mitigation |
|---|---|---|---|
| R1 | TikTok/Instagram block anonymous yt-dlp access or change formats | High / High | Tiered fallback to manual paste, pinned and auto-bumped yt-dlp, failure-rate dashboard by platform, recorded fixtures so CI stays green |
| R2 | LLM-estimated prices are inaccurate | High / Medium | Show "≈" and the confidence; one-tap user overrides that persist; Kroger real prices in Phase 2; budget meter shows a ±10% band |
| R3 | Allergen missed by extraction or canonicalization | Medium / High | Unmatched ingredients are treated as unsafe for users with allergies; ingredient allergen tags are seeded and curated; mandatory disclaimer acknowledgment; never trust LLM-generated recipes without the server-side filter |
| R4 | Solver infeasible with small libraries | High (new users) / Medium | AI-fill, relaxation ladder, explicit `min_feasible_budget_cents` messaging, seeded demo recipes on onboarding (optional ~20) |
| R5 | Local model too slow on the free VM | Medium / Medium | 3B model with constrained output, a benchmark gate (§9.1), one job at a time, caching, fixture mode in tests, and a fallback to manual paste |
| R6 | faster-whisper memory/CPU on a small host | Medium / Medium | `base` int8 model, beam size 1, max 15-min videos, concurrency of 1 for whisper, a 180 s timeout; degrade to tier 3 |
| R7 | Platform ToS / copyright concerns | Medium / Medium | Personal use, no media stored, creator attribution and backlink, facts-only extraction; no public recipe sharing in the MVP |
| R8 | Prompt injection via captions | Medium / Low | Forced-tool output, schema validation, server-side safety filters, no tools with side effects |
| R9 | Unit conversion errors skew costs | Medium / Medium | `pint` with a curated registry, property tests, `grams_per_unit` curation for top-100 ingredients, user-editable quantities |
| R10 | Backend/frontend agent drift | Medium / Medium | Generated client committed in the same PR as API changes, plus a CI codegen check |
| R11 | Supabase Free project pauses after 7 days of inactivity | Medium / Low | Weekly keep-alive run in `deploy.yml` (§10.6) |
| R12 | Private repo would block branch protection and CodeQL on the free plan | Resolved | The repo was made public, so both are free (§10.4) |

---

## 13. Implementation Notes (as built)

These are places where the code differs from the design above. The code is the source of truth; docs/STATUS.md lists open gaps.

| Area | As designed | As built |
|---|---|---|
| Jobs table (§3, §4) | `attempts <= 3` check | Migration 0003 added `status`, `payload`, `result`, `error`, and `lease_expires_at`, dropped the `attempts <= 3` check, and set the default max to 5 attempts. Leases expire after 8 minutes (5 before Tier 2), so handlers must be idempotent. |
| Job kinds (§3) | Fixed enum | Each new job kind needs its own migration with `alter type job_kind add value`. 0004 added `extract_recipe`; 0005 added the Tier 3 needs-input support. |
| Retries (§4) | Transient errors retry | Only `TransientJobError` retries (backoff `2^attempts × 10 s`). Any other exception, or an unknown kind, fails at once. |
| Worker wake-up (§4) | `LISTEN jobs_new` | Works only on a direct or session-mode connection. Through a transaction-mode pooler the worker falls back to 1 s polling. |
| Profile (§3, §7) | `user_id` column, `/me` | `profiles.id` is the user id. Endpoints are `GET/PUT /v1/profile`. A profile row must exist before importing, because `usage_counters` references it. |
| Diet (§6.2) | Rules for vegan and others | The schema enum has no `vegan`. Tofu, tempeh, and seitan are `meat_seafood`, so a name allow-list exempts them. Halal and kosher use a pork name heuristic. |
| Pricing (§5) | `quote(ingredient_ids, region)` returning a dict; sources llm, user, kroger | `quote(ingredients, zip3)` returns `list[PriceQuote]` with source `user`, `llm`, or `seed`. Seed rows are stored as `llm` in region `'000'` and reported as `seed`. A failed LLM batch leaves those ingredients unpriced. |
| Pantry (§3) | Staple flag per item | `pantry_items` has no staple column. The response carries the catalog's `is_staple`, read-only. |
| Import (§4) | Video and web in one path | Video links go through yt-dlp and captions; recipe sites go through schema.org JSON-LD first, then the LLM on cleaned page text. Error codes: `PRIVATE_VIDEO`, `UNSUPPORTED_URL`, `TOO_LONG`, `NO_TEXT`, `NOT_A_RECIPE`, `STRUCTURING_FAILED`, `LLM_BUDGET_EXCEEDED`, `EXTRACTION_FAILED`. Over the daily limit returns 429 `rate_limited`. |
| Tier 2 audio (§4.3) | Whisper `base`; 180 s total; job lease 5 min | Model `small` (setting `WHISPER_MODEL`), int8, beam 1, VAD. The `TIER2_ENABLED` flag turns the tier off. The 180 s limit covers the audio path only, so the worker job timeout is 420 s and the lease 480 s. Tier 2 runs only for videos of known duration ≤ 15 min, and not for YouTube videos that already have captions. One Tier 2 job runs at a time per worker process; a job that cannot get the slot within 30 s skips Tier 2. Any Tier 2 failure keeps the Tier 1 result and never retries the job. faster-whisper is the optional `whisper` extra; the Docker image installs it and ffmpeg. Audio lives only in a temp dir that is deleted on every exit. |
| LLM budget (§9) | Hard cap | The check is `>=` before each call, so one call can overshoot the cap. Fixture mode skips the database and the budget. |
| CI (§10.4) | `db` job on `supabase/**` | The `db` job also runs for `apps/api/**`, and runs `pytest -m db` against local Supabase. The Supabase CLI is pinned to 2.122.1 until `config.toml` moves from `[inbucket]` to `[local_smtp]`. `codegen` is a required check. |
| AI fill (§6.1) | Model returns recipes in the `save_recipe` schema | The `propose_recipes` schema is smaller: no `raw_text`, `prep_note` or `timer_seconds`, and it limits cuisine and tag vocabularies. The server builds `raw_text` from qty, unit and name. Proposals are canonicalized and run through `build_pool`. Any that fail it (allergen, unmatched line with an allergy, diet, dislike, too long) or repeat a library title are dropped and never saved. With an allergy on the profile, a proposal with any unmatched line is dropped, so few may survive. The call is one request with a 300 s timeout and a 4000-token cap, both unbenchmarked on the CPU 3B model. A model error leaves the pool unchanged. |
| Plan job (§4.5, §6) | `POST /plans` returns `202 {plan_id}`; the client polls `GET /plans/{id}` | `POST /v1/plans` returns `202 {plan_id, job_id, status}` and inserts the plan (`generating`) and its `generate_plan` job in one transaction. The client polls `GET /v1/plans/{id}`, not `/jobs/{id}`. A plan for the same week that is still generating is returned again without using the daily limit (`PLAN_GENERATIONS_PER_DAY`). The job has a 400 s budget; AI fill, price batches and the notes call each get only the time left after the solve and the final write. The cheaper AI-fill retry is skipped (the solver gets `allow_ai_fill_retry=False`) when under 160 s remain before the first solve. |
| Plan status (§3) | Stored statuses only | `failed` is derived on read: a plan still `generating` whose job failed, was cancelled or is gone reads as `failed` with `error_code` `PLAN_FAILED`. The raw job error is never returned. `infeasible` plans carry `infeasible_reason` (`too_few_recipes`, `over_budget`, `no_solution`) and the budget diagnosis. |
| Plan notes (§6.5, §9) | 300-token notes call | The `plan_notes` call allows 400 tokens and 60 s. Any model failure or timeout gives template notes and a template explanation, and the plan is still saved (`meal_plans.notes_source` is `template`, otherwise `llm`). |
| meal_plans (§3) | As in §3.2 | Migration 0006 added `job_id`, `notes_source`, `infeasible_reason`, `min_feasible_budget_cents` and `feasible_budget_cents` to `meal_plans`, and `plan_generations` to `usage_counters`. `plan_meals.est_cost_cents` is the meal's share of each purchase line, split by quantity; the staples allowance stays plan-level. |
| Plan start (§4.5) | Quota counted, then plan created | `POST /v1/plans` locks the user's profile row, then checks for a plan in flight, takes the daily quota and inserts the plan and its job in one transaction, so concurrent requests start one job and a failed or cancelled request gives the quota back by rolling back. A plan in flight is returned even if `budget_cents` differs. There is no unique index on `status = 'generating'`, because a failed plan stays `generating` in the database. |
| Plan job isolation (§6) | One transaction | AI fill runs on its own database session, so a timeout discards only that session and saves no AI recipes. The job commits before each model call (AI fill, each price batch, notes) so no connection is held open during one. `solve_week` takes `total_time_limit_seconds` (the job passes at most 40 s and never more than the time left before the final write): attempts are cut to the time left, and no further relaxation rung, AI-fill retry request or budget diagnosis starts after it. |
