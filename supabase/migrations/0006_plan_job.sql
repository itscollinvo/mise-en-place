-- Plan job (JYR-32): link a plan to its job, record where the notes came from, store the
-- infeasible diagnosis, and count plan generations per day.

-- 0001 already created job_kind with this value, so this is a no-op on a fresh database. It is
-- kept so the kind is declared by the migration that introduces its handler (as in 0004).
alter type job_kind add value if not exists 'generate_plan';

alter table public.meal_plans
  add column job_id uuid references public.jobs (id) on delete set null,
  add column notes_source text check (notes_source in ('llm', 'template')),
  add column infeasible_reason text
    check (infeasible_reason in ('too_few_recipes', 'over_budget', 'no_solution')),
  add column min_feasible_budget_cents integer check (min_feasible_budget_cents >= 0),
  add column feasible_budget_cents integer check (feasible_budget_cents >= 0);

create index meal_plans_user_week_idx
  on public.meal_plans (user_id, week_start, created_at desc);

alter table public.usage_counters
  add column plan_generations integer not null default 0;
