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
| `DATABASE_URL` | no (for now) | Postgres connection string |
| `LLM_BASE_URL` | no | Internal LLM server address |
| `LLM_MODE` | no | `fixture` or `live` (default `live`) |

Logs are JSON; the keys `allergies`, `diet`, `dislikes` and any key containing `token` or `secret`
are redacted.
