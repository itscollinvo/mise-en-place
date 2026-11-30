<img src="assets/icon.svg" width="64" height="64" alt="">

# mise-en-place

## Getting started

Prerequisites: Node 20+, pnpm, [uv](https://docs.astral.sh/uv/), Docker.

```sh
pnpm install                 # JS workspace deps
cd apps/api && uv sync       # Python deps (Python 3.12)
cp .env.example .env         # fill in values (never commit .env)
pnpm dev                     # run workspace dev scripts
docker compose up            # api + worker (add --profile llm for the local LLM)
```

Other root scripts: `pnpm lint`, `pnpm typecheck`, `pnpm test`, `pnpm gen:api`
(the last one needs JYR-9). Design docs are in `docs/`.

Created in [T3 Code](https://t3.codes).
