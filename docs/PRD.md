# Mise en Place — Product Requirements Document

| | |
|---|---|
| **Status** | Draft v1.1 · 2026-11-30 · $0 stack |
| **Owner** | Collin Vo |
| **Type** | Portfolio project (built to production quality, may launch later) |
| **Companion doc** | [SSD.md](./SSD.md): system design |

> *Mise en place* (mee-zah-plahs): "everything in its place." Prepare and organize everything before cooking begins.

---

## 1. Problem

People save cooking videos on TikTok, Instagram, Facebook, and YouTube that they never cook. The recipe sits in a caption or in someone's voiceover, the ingredient list is incomplete, and nothing connects those saved videos to what's in the fridge, what the week's groceries will cost, or what was cooked last night. Weekly meal planning is therefore either repetitive (the same five meals) or expensive and wasteful (one-off ingredients that rot, and leftovers that get thrown out).

## 2. Vision

Paste a video link and get a real recipe. Set a weekly budget and get a varied week of dinners that fits it. Meals build on each other, so Monday's roast chicken becomes Tuesday's tacos and the half-bunch of cilantro gets used up. Then shop from one consolidated grocery list. Later, send that list straight to a store cart.

## 3. Goals and non-goals

### Goals (MVP)
1. **G1: Video → recipe.** Turn a public video link into a structured, editable recipe in under 60 s for most links.
2. **G2: Budget-true weekly plan.** Generate a 7-dinner plan whose estimated cost is at or below the user's weekly budget.
3. **G3: Variety.** No cuisine repeats on consecutive days, with a deliberate mix of flavors and textures.
4. **G4: Low waste.** At least one planned leftover chain per week (when the budget and library allow), and maximum reuse of partially used ingredients.
5. **G5: Shoppable list.** A consolidated grocery list, net of pantry items, grouped by aisle and exportable.

### Non-goals (MVP)
- Real store prices, store selection, and online ordering (Phase 2: Kroger; Phase 3: Instacart).
- Breakfast and lunch planning; only dinners are planned.
- Nutrition and macro tracking.
- Native mobile apps (the app is responsive web only).
- Social features: sharing plans, following users.
- Non-US regions, currencies, or metric units.

## 4. Target users and personas

The general consumer, with household size as a setting.

| Persona | Context | Key need |
|---|---|---|
| **Sam, the budget solo cook** (student or young professional) | $50–70/week, cooks for one, saves a lot of TikToks | Turn saved videos into cheap, non-boring dinners without buying a whole bottle of fish sauce for one meal |
| **The Nguyens, a family of 4** | $150–200/week, one picky kid, one nut allergy | Variety that is safe for everyone, and leftovers that don't feel like leftovers |
| **Priya, the meal-prepper** | Cooks big on Sundays | Plan a big cook that remixes across cuisines all week |

## 5. User stories

### Onboarding and profile
- **US-1.** As a new user, I sign up with email or a magic link or Google, so my library and plans are saved.
- **US-2.** As a user, I set household size, weekly dinner budget (USD), ZIP code, diet type (omnivore, vegetarian, vegan, pescatarian), allergies, dislikes, and favorite cuisines.
- **US-3.** As a user, I see a clear notice that allergy filtering depends on extracted ingredients and that I must verify them.

### Recipe import and library
- **US-4.** As a user, I paste a TikTok, Instagram, Facebook, or YouTube link, and the app returns a structured recipe: title, servings, ingredients with quantities, steps, cuisine, and flavor and texture tags.
- **US-5.** As a user, I see import progress ("Reading caption…", "Listening to video…") and get the result without refreshing.
- **US-6.** As a user, if the app can't find a full recipe, it shows what it found and lets me paste the caption or text, or edit the recipe manually.
- **US-7.** As a user, I can also add a recipe from a regular recipe web page URL, or by typing it in.
- **US-8.** As a user, I can edit any field of a recipe and scale servings.
- **US-9.** As a user, I can browse and search my library by name, cuisine, or ingredient.

### Pantry
- **US-10.** As a user, I maintain a simple pantry (staples and items on hand) so the planner treats them as already paid for and uses them first.

### Planning
- **US-11.** As a user, I click **Plan my week** and get 7 dinners that fit my budget, respect my allergies and diet, and vary in cuisine, flavor, and texture.
- **US-12.** As a user, I see which days reuse an earlier dish ("Leftover roast chicken → chicken tinga tacos") with short transformation instructions.
- **US-13.** As a user, I see each meal's estimated cost and the weekly total against my budget.
- **US-14.** As a user, I can swap one meal, lock meals I like, and regenerate the rest.
- **US-15.** As a user, if my library is too small or too expensive, the app proposes new AI-generated recipes to fill the gaps, clearly labeled as AI-suggested.
- **US-16.** As a user, I get a short explanation of why the plan looks the way it does (budget headroom, shared ingredients).

### Grocery list
- **US-17.** As a user, I get one consolidated list for the week: quantities merged across recipes, rounded to purchasable package sizes, minus pantry items, and grouped by store section.
- **US-18.** As a user, I can check off items in the store on my phone.
- **US-19.** As a user, I can export or share the list as plain text, CSV, or a read-only share link.
- **US-20.** As a user, I can correct an item's price, and future estimates for that ingredient use my price.

### Phase 2 (designed for, not built in MVP)
- **US-21.** As a user, I share my location or ZIP, pick a nearby Kroger-family store, and see real prices.
- **US-22.** As a user, I send my grocery list to my Kroger cart for pickup or delivery.

## 6. Functional requirements

### 6.1 Recipe extraction (tiered fallback)
| ID | Requirement | Priority |
|---|---|---|
| FR-1 | Accept links from TikTok, Instagram (reels and posts), Facebook (videos and reels), YouTube (videos and Shorts), and generic recipe web pages. | P0 |
| FR-2 | **Tier 1:** fetch public metadata (title, caption, description, YouTube transcript) and structure it with an LLM. | P0 |
| FR-3 | **Tier 2:** if Tier 1 is incomplete, transcribe the audio (local Whisper) and structure the caption plus the transcript. | P0 |
| FR-4 | **Tier 3:** if Tier 2 is incomplete, show a partial result and ask the user to paste text or edit. | P0 |
| FR-5 | Map each ingredient to a canonical ingredient, which is used for pricing, merging, and allergy checks. | P0 |
| FR-6 | Cache extraction by normalized URL, so re-importing the same video is instant and free. | P0 |
| FR-7 | Never store video or audio files. Delete temporary audio after transcription. | P0 |
| FR-8 | For generic web pages, prefer schema.org `Recipe` JSON-LD before the LLM. | P1 |

### 6.2 Pricing
| ID | Requirement | Priority |
|---|---|---|
| FR-9 | Estimate the regional unit price per canonical ingredient (by ZIP3) with an LLM, and cache it with a TTL. | P0 |
| FR-10 | Cost meals at **package granularity** (you buy a whole bunch or bag), and track the leftover quantity for reuse. | P0 |
| FR-11 | User price overrides take precedence and persist. | P0 |
| FR-12 | The price source is pluggable (`PriceProvider`), so Kroger can be swapped in for Phase 2. | P0 |

### 6.3 Planner
| ID | Requirement | Priority |
|---|---|---|
| FR-13 | Plan 7 dinners for a week starting on a user-chosen date. | P0 |
| FR-14 | **Hard constraints:** total ≤ budget, no allergen or diet violations, no same cuisine on consecutive days. | P0 |
| FR-15 | **Leftover chains:** a recipe flagged `yields_leftovers` can feed the next day's meal, with an LLM-written transformation. | P0 |
| FR-16 | **Shared ingredients:** reward plans that use up partial packages across meals. | P0 |
| FR-17 | **Variety score:** maximize flavor and texture diversity across the week. | P0 |
| FR-18 | Use pantry items first, at $0. | P0 |
| FR-19 | Lock, swap, and regenerate individual meals. | P0 |
| FR-20 | AI-fill new recipe proposals when the candidate pool is too small or too expensive. | P0 |
| FR-21 | If the plan is infeasible, say which constraint blocked it (e.g. "Budget too low by ~$12. Raise it, or allow repeat cuisines?"). | P1 |

### 6.4 Grocery list
| ID | Requirement | Priority |
|---|---|---|
| FR-22 | Merge quantities across meals, with unit normalization. | P0 |
| FR-23 | Subtract pantry items, and group by aisle/category. | P0 |
| FR-24 | Provide check-off state that is mobile-friendly and persisted. | P0 |
| FR-25 | Export as text or CSV, and offer a read-only share link. | P1 |

## 7. Non-functional requirements
- **Performance:** the planner returns in under 5 s (p95). Tier-1 extraction takes under 15 s; Tier-2 takes under 90 s for a 3-minute video.
- **Cost:** $0 total. Every service runs on a free tier, and the LLM runs locally on the free VM. Cache aggressively, and limit each user to 15 imports per day.
- **Privacy:** store ZIP only, never GPS. Allergies and diet are visible only to their owner (row-level security) and never logged. The app deletes all of a user's data on request.
- **Accessibility:** WCAG 2.2 AA, mobile-first, usable one-handed in a grocery store.
- **Compliance:** personal-use extraction of public content only. Store no media. Credit and link the original creator on every imported recipe.
- **Quality:** CI-gated lint, typecheck, and tests. Solver and extraction have unit tests with recorded fixtures. Deploys run from `master` only after CI passes.

## 8. UX principles and design direction
- **Warm, editorial kitchen:** cream and herb-green palette, serif display headings, and generous whitespace. It should feel like a cookbook, not a spreadsheet.
- **The paste box is the hero:** a big "Paste a video link" input on the home screen.
- **The week at a glance:** seven cards, with leftover chains drawn as connectors between days and the budget bar always visible.
- **Honest AI:** label AI-suggested recipes and estimated prices, and make every AI output editable.
- **Grocery mode:** big tap targets, check-off, and a screen that stays awake.

## 9. Success metrics (portfolio and demo)
| Metric | Target |
|---|---|
| Extraction success (usable recipe without manual paste) on a 30-link test set | ≥ 75% |
| Plans within budget | 100% (hard constraint) |
| Plans with no consecutive cuisine repeat | 100% |
| Plans with ≥ 1 leftover chain (library ≥ 10 recipes) | ≥ 80% |
| Ingredient packages fully used, versus naive per-recipe buying | +25% |
| Time from paste to recipe (Tier 1, p50) | < 10 s |
| Tier 1 import time on the free VM (p50) | < 60 s |

## 10. Release plan

| Milestone | Scope |
|---|---|
| **M0: Foundations** | Monorepo, CI, Supabase (auth and schema), design tokens, app shell |
| **M1: Recipe library** | Manual and URL recipes, editor, canonical ingredients |
| **M2: Video import** | Tiers 1 to 3, job queue, progress UI, cache |
| **M3: Pricing and pantry** | Seeded prices with LLM estimates as fallback, overrides, pantry |
| **M4: Planner** | CP-SAT solver, leftover chains, AI-fill, plan UI, swap and lock |
| **M5: Grocery list** | Merge, package rounding, check-off, export and share |
| **M6: Polish and demo** | Onboarding, empty states, accessibility pass, seeded demo account, deploy |
| **Phase 2** | Kroger: store locator, real prices, cart add |
| **Phase 3** | Instacart; breakfast and lunch; nutrition |

## 11. Risks
| Risk | Mitigation |
|---|---|
| TikTok and Instagram block or change scraping | Tiered fallback ending in manual paste. Pin and update yt-dlp. Contract tests with recorded fixtures. |
| LLM price estimates are inaccurate | Label them as estimates, honor user overrides, and replace them with Kroger prices in Phase 2 |
| Allergen missed by extraction | Hard filter, an explicit disclaimer, and an "Ingredients verified" toggle per recipe |
| Whisper RAM and CPU on a free host | Base int8 model, one concurrent job, and the option to disable Tier 2 by flag |
| Local model too slow on the free VM | 3B model with constrained output, a benchmark gate before launch (SSD §9.1), URL cache, one job at a time, and per-user limits |

## 12. Open questions
- Should leftover chains ever span two days (e.g. Monday to Wednesday)? The MVP spans one day only.
- Should the seeded demo account ship with a starter recipe library for a cold start?
- Does the share link for the grocery list expire?
