-- 0002_rls.sql: row level security (SSD 3.4).
-- The service role bypasses RLS by design. anon gets no access to any table.

alter table public.profiles             enable row level security;
alter table public.ingredients          enable row level security;
alter table public.pantry_items         enable row level security;
alter table public.recipes              enable row level security;
alter table public.recipe_ingredients   enable row level security;
alter table public.recipe_steps         enable row level security;
alter table public.extraction_jobs      enable row level security;
alter table public.jobs                 enable row level security;
alter table public.price_estimates      enable row level security;
alter table public.user_price_overrides enable row level security;
alter table public.meal_plans           enable row level security;
alter table public.plan_meals           enable row level security;
alter table public.grocery_lists        enable row level security;
alter table public.grocery_items        enable row level security;
alter table public.usage_counters       enable row level security;

-- anon: no privileges on any app table (there is no anonymous policy).
revoke all on all tables in schema public from anon;
-- jobs is service role only: no privileges for authenticated either (and no policies).
revoke all on public.jobs from authenticated;
-- Global reference data: authenticated users may only read.
revoke insert, update, delete, truncate on public.ingredients, public.price_estimates from authenticated;

-- Global read-only tables.
create policy ingredients_select on public.ingredients
  for select to authenticated using (true);
create policy price_estimates_select on public.price_estimates
  for select to authenticated using (true);

-- profiles: owned by id.
create policy profiles_owner on public.profiles
  for all to authenticated
  using (id = (select auth.uid()))
  with check (id = (select auth.uid()));

-- Directly user-owned tables.
create policy pantry_items_owner on public.pantry_items
  for all to authenticated
  using (user_id = (select auth.uid())) with check (user_id = (select auth.uid()));
create policy recipes_owner on public.recipes
  for all to authenticated
  using (user_id = (select auth.uid())) with check (user_id = (select auth.uid()));
create policy extraction_jobs_owner on public.extraction_jobs
  for all to authenticated
  using (user_id = (select auth.uid())) with check (user_id = (select auth.uid()));
create policy user_price_overrides_owner on public.user_price_overrides
  for all to authenticated
  using (user_id = (select auth.uid())) with check (user_id = (select auth.uid()));
create policy meal_plans_owner on public.meal_plans
  for all to authenticated
  using (user_id = (select auth.uid())) with check (user_id = (select auth.uid()));
create policy grocery_lists_owner on public.grocery_lists
  for all to authenticated
  using (user_id = (select auth.uid())) with check (user_id = (select auth.uid()));
create policy usage_counters_owner on public.usage_counters
  for all to authenticated
  using (user_id = (select auth.uid())) with check (user_id = (select auth.uid()));

-- Child tables: ownership through the parent.
create policy recipe_ingredients_owner on public.recipe_ingredients
  for all to authenticated
  using (exists (select 1 from public.recipes r where r.id = recipe_id and r.user_id = (select auth.uid())))
  with check (exists (select 1 from public.recipes r where r.id = recipe_id and r.user_id = (select auth.uid())));
create policy recipe_steps_owner on public.recipe_steps
  for all to authenticated
  using (exists (select 1 from public.recipes r where r.id = recipe_id and r.user_id = (select auth.uid())))
  with check (exists (select 1 from public.recipes r where r.id = recipe_id and r.user_id = (select auth.uid())));
create policy plan_meals_owner on public.plan_meals
  for all to authenticated
  using (exists (select 1 from public.meal_plans p where p.id = plan_id and p.user_id = (select auth.uid())))
  with check (exists (select 1 from public.meal_plans p where p.id = plan_id and p.user_id = (select auth.uid())));
create policy grocery_items_owner on public.grocery_items
  for all to authenticated
  using (exists (select 1 from public.grocery_lists g where g.id = list_id and g.user_id = (select auth.uid())))
  with check (exists (select 1 from public.grocery_lists g where g.id = list_id and g.user_id = (select auth.uid())));
