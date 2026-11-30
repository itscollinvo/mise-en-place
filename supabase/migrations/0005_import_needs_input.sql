alter table public.jobs drop constraint jobs_status_check;
alter table public.jobs add constraint jobs_status_check
  check (status in ('queued', 'running', 'needs_input', 'succeeded', 'failed', 'cancelled'));

-- Older workers represented recoverable imports as failures or flagged drafts.
update public.jobs
set status = 'needs_input', done = true, run_after = now()
where kind = 'extract_recipe'
  and (
    (status = 'failed' and split_part(error, ': ', 1) = 'SourceError'
      and split_part(error, ': ', 2) in (
        'UNSUPPORTED_URL', 'PRIVATE_VIDEO', 'TOO_LONG', 'NO_TEXT',
        'FETCH_FAILED', 'STRUCTURING_FAILED', 'LLM_BUDGET_EXCEEDED'
      ))
    or (status = 'succeeded' and (result->>'needs_input' = 'true' or result->>'needs_tier2' = 'true'))
  );

create index jobs_needs_input_idx on public.jobs (run_after) where status = 'needs_input';

create trigger jobs_after_resume_notify
  after update on public.jobs
  for each row when (old.status = 'needs_input' and new.status = 'queued')
  execute function public.jobs_notify();
