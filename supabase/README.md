# supabase

Database, auth, and storage config for Mise en Place (Postgres 15).

- `config.toml`: Supabase CLI config for the local stack.
- `migrations/*.sql`: the single source of truth for the schema (SSD 1.2). `0001_init.sql` creates the tables and enums. `0002_rls.sql` enables row-level security and the policies.
- `tests/rls_test.sql`: pgTAP tests for RLS.
- `seed.sql`: starter data (ingredients, prices). Not present yet; it is JYR-8.

## Local workflow

Requires Docker and the [Supabase CLI](https://supabase.com/docs/guides/cli).

```sh
supabase start        # start the local stack
supabase db reset     # drop and re-apply all migrations (and seed.sql once it exists)
supabase test db      # run the pgTAP tests in supabase/tests
```

Add schema changes as new numbered files in `migrations/`. Do not edit applied migrations.
