-- 0001_init.sql: Mise en Place schema (SSD section 3).
-- All tables live in public. PKs are uuid default gen_random_uuid() (built in on PG15).
-- Money is integer cents. Quantities are numeric(10,3).

create extension if not exists pg_trgm with schema extensions;

-- 3.1 Enums
create type source_type   as enum ('video','url','manual','ai');
create type platform      as enum ('tiktok','instagram','facebook','youtube','web','other');
create type job_status    as enum ('queued','fetching_metadata','transcribing','structuring','needs_input','succeeded','failed','cancelled');
create type job_kind      as enum ('extract_recipe','generate_plan','estimate_prices');
create type price_source  as enum ('llm','user','kroger');
create type plan_status   as enum ('draft','generating','ready','active','archived','infeasible');
create type unit_kind     as enum ('mass','volume','count');
create type ingredient_category as enum ('produce','meat_seafood','dairy_eggs','bakery','pantry_dry','canned_jarred','spices','frozen','condiments','beverages','other');

-- profiles: 1:1 with auth.users
create table public.profiles (
  id uuid primary key references auth.users (id) on delete cascade,
  display_name text,
  household_size smallint not null default 2 check (household_size between 1 and 12),
  zip char(5),
  zip3 char(3) generated always as (left(zip, 3)) stored,
  diet text[] not null default '{}',
  allergies text[] not null default '{}',
  dislikes uuid[] not null default '{}',
  cuisine_prefs jsonb not null default '{}'::jsonb,
  weekly_budget_cents integer check (weekly_budget_cents > 0),
  max_cook_minutes smallint check (max_cook_minutes > 0),
  units text not null default 'imperial',
  onboarded_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

-- ingredients: canonical catalog
create table public.ingredients (
  id uuid primary key default gen_random_uuid(),
  name text not null unique,
  aliases text[] not null default '{}',
  category ingredient_category not null default 'other',
  default_unit text,
  unit_kind unit_kind,
  grams_per_unit numeric,
  package_size numeric,
  package_unit text,
  allergens text[] not null default '{}',
  shelf_life_days smallint,
  is_staple boolean not null default false
);
create index ingredients_name_trgm_idx on public.ingredients using gin (name extensions.gin_trgm_ops);
create index ingredients_aliases_idx on public.ingredients using gin (aliases);

-- pantry_items
create table public.pantry_items (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references public.profiles (id) on delete cascade,
  ingredient_id uuid not null references public.ingredients (id),
  qty numeric(10,3),
  unit text,
  expires_on date,
  updated_at timestamptz not null default now(),
  unique (user_id, ingredient_id)
);

-- recipes
create table public.recipes (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references public.profiles (id) on delete cascade,
  title text not null,
  source_type source_type not null default 'manual',
  source_url text,
  source_url_hash char(64),
  platform platform,
  author_handle text,
  servings smallint,
  cuisine text,
  flavor_tags text[] not null default '{}',
  texture_tags text[] not null default '{}',
  cook_minutes smallint,
  yields_leftovers boolean not null default false,
  leftover_servings smallint,
  leftover_base_tag text,
  consumes_leftover_tag text,
  image_path text,
  extraction_confidence real check (extraction_confidence between 0 and 1),
  notes text,
  est_cost_cents integer check (est_cost_cents >= 0),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index recipes_user_id_idx on public.recipes (user_id);
create index recipes_source_url_hash_idx on public.recipes (source_url_hash);

-- recipe_ingredients
create table public.recipe_ingredients (
  id uuid primary key default gen_random_uuid(),
  recipe_id uuid not null references public.recipes (id) on delete cascade,
  ingredient_id uuid references public.ingredients (id),
  raw_text text,
  qty numeric(10,3),
  unit text,
  prep_note text,
  optional boolean not null default false,
  position smallint
);
create index recipe_ingredients_recipe_id_idx on public.recipe_ingredients (recipe_id);
create index recipe_ingredients_ingredient_id_idx on public.recipe_ingredients (ingredient_id);

-- recipe_steps
create table public.recipe_steps (
  id uuid primary key default gen_random_uuid(),
  recipe_id uuid not null references public.recipes (id) on delete cascade,
  position smallint,
  text text not null,
  timer_seconds integer
);
create index recipe_steps_recipe_id_idx on public.recipe_steps (recipe_id);

-- extraction_jobs
create table public.extraction_jobs (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references public.profiles (id) on delete cascade,
  source_url text,
  source_url_hash char(64),
  platform platform,
  status job_status not null default 'queued',
  tier_reached smallint check (tier_reached in (1, 2, 3)),
  model_used text,
  confidence real,
  raw_metadata jsonb,
  transcript text,
  user_text text,
  draft jsonb,
  recipe_id uuid references public.recipes (id) on delete set null,
  error_code text,
  error text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  finished_at timestamptz
);
create index extraction_jobs_user_id_idx on public.extraction_jobs (user_id);
create index extraction_jobs_source_url_hash_idx on public.extraction_jobs (source_url_hash);

-- jobs: generic queue (service role only)
create table public.jobs (
  id uuid primary key default gen_random_uuid(),
  kind job_kind not null,
  ref_id uuid,
  user_id uuid,
  run_after timestamptz not null default now(),
  attempts smallint not null default 0 check (attempts <= 3),
  locked_at timestamptz,
  locked_by text,
  done boolean not null default false
);
create index jobs_pending_idx on public.jobs (done, run_after) where not done;

-- price_estimates: shared regional cache
create table public.price_estimates (
  id uuid primary key default gen_random_uuid(),
  ingredient_id uuid not null references public.ingredients (id) on delete cascade,
  region char(3) not null,
  unit text,
  unit_price_cents integer check (unit_price_cents >= 0),
  package_price_cents integer check (package_price_cents >= 0),
  source price_source not null default 'llm',
  confidence real,
  fetched_at timestamptz not null default now(),
  expires_at timestamptz,
  unique (ingredient_id, region, source)
);

-- user_price_overrides
create table public.user_price_overrides (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references public.profiles (id) on delete cascade,
  ingredient_id uuid not null references public.ingredients (id),
  package_price_cents integer not null check (package_price_cents >= 0),
  package_size numeric,
  package_unit text,
  store_label text,
  updated_at timestamptz not null default now(),
  unique (user_id, ingredient_id)
);

-- meal_plans
create table public.meal_plans (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references public.profiles (id) on delete cascade,
  week_start date not null,
  budget_cents integer check (budget_cents > 0),
  total_est_cents integer check (total_est_cents >= 0),
  status plan_status not null default 'draft',
  solver text check (solver in ('cpsat', 'greedy')),
  relaxed_constraints text[] not null default '{}',
  explanation text,
  variety_score real,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index meal_plans_user_id_idx on public.meal_plans (user_id);
create unique index meal_plans_user_week_live_uniq
  on public.meal_plans (user_id, week_start) where status in ('ready', 'active');

-- plan_meals
create table public.plan_meals (
  id uuid primary key default gen_random_uuid(),
  plan_id uuid not null references public.meal_plans (id) on delete cascade,
  day smallint not null check (day between 0 and 6),
  slot text not null default 'dinner',
  recipe_id uuid not null references public.recipes (id),
  servings smallint,
  is_leftover_of uuid references public.plan_meals (id) on delete set null,
  transformation_note text,
  est_cost_cents integer check (est_cost_cents >= 0),
  locked boolean not null default false,
  unique (plan_id, day, slot)
);
create index plan_meals_recipe_id_idx on public.plan_meals (recipe_id);

-- grocery_lists
create table public.grocery_lists (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references public.profiles (id) on delete cascade,
  plan_id uuid not null unique references public.meal_plans (id) on delete cascade,
  total_est_cents integer check (total_est_cents >= 0),
  share_token text unique,
  share_expires_at timestamptz,
  created_at timestamptz not null default now()
);
create index grocery_lists_user_id_idx on public.grocery_lists (user_id);

-- grocery_items
create table public.grocery_items (
  id uuid primary key default gen_random_uuid(),
  list_id uuid not null references public.grocery_lists (id) on delete cascade,
  ingredient_id uuid references public.ingredients (id),
  display_name text not null,
  qty numeric(10,3),
  unit text,
  needed_qty numeric(10,3),
  est_cost_cents integer check (est_cost_cents >= 0),
  category ingredient_category,
  in_pantry boolean not null default false,
  checked boolean not null default false,
  used_by uuid[] not null default '{}'
);
create index grocery_items_list_id_idx on public.grocery_items (list_id);

-- usage_counters: rate limits and cost tracking
create table public.usage_counters (
  user_id uuid not null references public.profiles (id) on delete cascade,
  day date not null,
  imports integer not null default 0,
  llm_input_tokens integer not null default 0,
  llm_output_tokens integer not null default 0,
  primary key (user_id, day)
);
