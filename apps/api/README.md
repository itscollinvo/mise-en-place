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

## Database layer

`mise.db` holds the async SQLAlchemy engine (`DATABASE_URL`, asyncpg), the `get_session` dependency
and ORM models. Migrations stay in `supabase/migrations`; do not create tables from the models.

The API connects with the service role, so RLS does not apply. Every query must filter on the
`user_id` from `current_user`.

Integration note: tests use an in-memory fake repo and need no database. To check against Postgres,
run `supabase start`, apply the migrations, set `DATABASE_URL` to the local connection string, start
the API, and call `PUT` then `GET /v1/profile` with a token for a user that exists in `auth.users`
(`profiles.id` references it).
