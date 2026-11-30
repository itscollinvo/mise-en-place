-- Tier 1 extraction (JYR-20): the extract_recipe job kind.
-- 0001 already created job_kind with this value, so this is a no-op on a fresh database. It is kept
-- so the kind is declared by the migration that introduces its handler.
alter type job_kind add value if not exists 'extract_recipe';

-- The URL-hash draft cache looks up succeeded extractions by payload hash.
create index if not exists jobs_extract_url_hash_idx
  on public.jobs ((payload ->> 'url_hash'))
  where status = 'succeeded';
