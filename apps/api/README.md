# Mise en Place API

FastAPI service. All routes live under `/v1`. Errors use `{"error": {"code", "message"}}`.
Protected routes need `Authorization: Bearer <Supabase access token>`, verified against
`{SUPABASE_URL}/auth/v1/.well-known/jwks.json` (keys cached 10 minutes, `aud` must match).

## Run locally

```bash
cd apps/api
uv sync
export SUPABASE_URL=http://127.0.0.1:54321   # or put values in a .env file (never commit it)
uv run uvicorn mise.main:app --reload
curl localhost:8000/v1/health
```

Checks: `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy src`, `uv run pytest`.
Tests need no network; they stub the JWKS with a generated RSA key.

## Regenerate the TypeScript client

After any endpoint or schema change, from the repo root:

```bash
pnpm gen:api
```

This runs `uv run python -m mise.export_openapi > packages/api-client/openapi.json` and then
`openapi-typescript` to write `packages/api-client/src/schema.d.ts`. Commit the result in the same
PR. The `codegen` CI job fails if the committed client is stale. Only
`packages/api-client/src/index.ts` is hand-written.

## Environment variables

| Name | Required | Notes |
|---|---|---|
| `SUPABASE_URL` | yes (for auth) | Project URL; used to locate the JWKS |
| `SUPABASE_JWT_AUDIENCE` | no | Default `authenticated` |
| `DATABASE_URL` | for DB routes | Postgres connection string (service role). `postgresql://` is rewritten to `postgresql+asyncpg://`. Without it, DB routes return 503 |
| `LLM_BASE_URL` | no | Internal LLM server address |
| `LLM_MODE` | no | `fixture` or `live` (default `live`) |

Logs are JSON; the keys `allergies`, `diet`, `dislikes` and any key containing `token` or `secret`
are redacted.

## Profile endpoints

Both need a bearer token. The id always comes from the verified token, never the body.

| Method | Path | Notes |
|---|---|---|
| GET | `/v1/profile` | The caller's profile, or 404 `not_found` if none exists |
| PUT | `/v1/profile` | Upsert. Validates household_size 1-12, `weekly_budget_cents` > 0 (integer cents), 5-digit `zip`, diet and allergy enums, dislikes as ingredient uuids, cuisines from the controlled vocabulary. Sets `onboarded_at` on first save |

## Job queue and worker

Background work runs through the Postgres `jobs` table (SSD 1.2, 4.5). There is no HTTP endpoint
for jobs yet; code enqueues with `PgJobQueue.enqueue(kind, payload, user_id, run_after)` from
`mise/jobs/queue.py`. Handlers are registered by kind in `mise/jobs/handlers.py` (only `noop` today).

Run the worker (needs `DATABASE_URL`, migrations through `0003_jobs_notify.sql` applied):

```bash
cd apps/api
uv run python -m mise.worker
```

Use a direct or session-mode connection string. `LISTEN jobs_new` does not work through a
transaction-mode pooler; if listening fails the worker logs `listen_error` and falls back to
1 s polling.

Lifecycle: `queued` -> `running` (claimed with `FOR UPDATE SKIP LOCKED`, `attempts + 1`, 5 minute
lease in `lease_expires_at`) -> `succeeded` (`result` stored) or `failed` (`error` stored).
A failed attempt that may be retried goes back to `queued` with a later `run_after`.
The worker polls every 1 s when idle and wakes early when an insert fires `pg_notify('jobs_new')`.
It runs 2 jobs at once and handles SIGTERM/SIGINT by finishing in-flight jobs, then exiting.

Retry rules:

- Raise `TransientJobError` for network, 429 and 5xx errors. The job retries after
  `2^attempts * 10` seconds (20 s, 40 s, 80 s, 160 s) until `attempts` reaches the max (default 5),
  then fails. A handler that exceeds its 240 s timeout counts as transient.
- Raise `PermanentJobError`, or any other exception, to fail at once with no retry. An unknown job
  kind is permanent. `jobs.error` holds `ExceptionType: message` (500 characters max).
- If a worker dies, its job stays `running` until the lease expires, then it is returned to the
  queue (or failed if attempts are used up). Handlers should be idempotent.

Logs record `worker_started`, `job_claimed`, `job_completed`, `job_retried`, `job_failed` with a
short job id (8 characters), kind and attempt. Payloads, user ids and diet or allergy data are never
logged.

Tests: the queue rules and worker loop run against an in-memory fake. The SKIP LOCKED and lease
tests are marked `db` and skipped unless `DATABASE_URL` is set; run them with
`DATABASE_URL=... uv run pytest -m db` against a database with the migrations applied (the `db` CI
job does this against `supabase start`).

## Database layer

`mise.db` holds the async SQLAlchemy engine (`DATABASE_URL`, asyncpg), the `get_session` dependency
and ORM models. Migrations stay in `supabase/migrations`; do not create tables from the models.

The API connects with the service role, so RLS does not apply. Every query must filter on the
`user_id` from `current_user`.

Integration note: tests use an in-memory fake repo and need no database. To check against Postgres,
run `supabase start`, apply the migrations, set `DATABASE_URL` to the local connection string, start
the API, and call `PUT` then `GET /v1/profile` with a token for a user that exists in `auth.users`
(`profiles.id` references it).
