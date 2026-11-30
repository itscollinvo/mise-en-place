-- Job queue support (JYR-10): columns the worker needs, a test kind, and a wake-up notification.

alter type job_kind add value if not exists 'noop';

alter table public.jobs
  add column status text not null default 'queued'
    check (status in ('queued', 'running', 'succeeded', 'failed')),
  add column payload jsonb not null default '{}'::jsonb,
  add column result jsonb,
  add column error text,
  add column lease_expires_at timestamptz;

-- 0001 capped attempts at 3; the worker's default max is 5 (configurable).
alter table public.jobs drop constraint jobs_attempts_check;
alter table public.jobs add constraint jobs_attempts_check check (attempts >= 0);

create or replace function public.jobs_notify() returns trigger
language plpgsql as $$
begin
  perform pg_notify('jobs_new', '');
  return null;
end;
$$;

create trigger jobs_after_insert_notify
  after insert on public.jobs
  for each statement execute function public.jobs_notify();
