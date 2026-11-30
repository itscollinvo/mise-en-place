"""The only path to the model: llama.cpp `llama-server` via /v1/chat/completions (SSD 9).

Never logs prompts or responses (they can hold allergies/diet, SSD 10.1), only the call name
and token counts.
"""

import asyncio
import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import jsonschema

from mise.config import Settings, get_settings
from mise.db.engine import get_sessionmaker
from mise.llm.errors import (
    LLMBudgetExceeded,
    LLMFixtureMissing,
    LLMSchemaError,
    LLMTimeout,
    LLMUnavailable,
)
from mise.llm.usage import SessionFactory, UsageStore
from mise.log import get_logger

log = get_logger("mise.llm")

FIXTURE_DIR = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "llm"
MODEL_NAME = "qwen2.5-3b-instruct"


@dataclass(frozen=True)
class LLMResult:
    data: dict[str, Any]
    input_tokens: int
    output_tokens: int


def build_payload(
    *, system: str, user: str, schema: dict[str, Any], schema_name: str, max_tokens: int
) -> dict[str, Any]:
    return {
        "model": MODEL_NAME,
        # System prompt first and fixed, so llama-server reuses its KV cache.
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": schema_name, "strict": True, "schema": schema},
        },
        "max_tokens": max_tokens,
        "temperature": 0,
        "cache_prompt": True,
    }


def request_hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def fixture_path(fixture_dir: Path, name: str, digest: str) -> Path:
    return fixture_dir / f"{name}.{digest[:16]}.json"


class LLMClient:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        session_factory: SessionFactory | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        fixture_dir: Path | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._session_factory = session_factory
        self._transport = transport
        self._fixture_dir = fixture_dir or FIXTURE_DIR
        # One model call at a time per process. This matches `llama-server --parallel 1`; more
        # concurrency would only queue on the server and eat into the per-call timeout.
        self._semaphore = asyncio.Semaphore(1)

    def _usage(self) -> UsageStore:
        return UsageStore(self._session_factory or (lambda: get_sessionmaker()()))

    async def call(
        self,
        *,
        name: str,
        user_id: uuid.UUID,
        system: str,
        user: str,
        schema: dict[str, Any],
        max_tokens: int,
        timeout: float | None = None,
    ) -> LLMResult:
        """Run one schema-constrained call. `name` identifies the call type (logs, fixtures)."""
        payload = build_payload(
            system=system, user=user, schema=schema, schema_name=name, max_tokens=max_tokens
        )
        async with self._semaphore:
            if self._settings.LLM_MODE == "fixture":
                # Fixture mode touches neither the network nor the database.
                data, tok_in, tok_out = self._replay(name, payload)
            else:
                day = datetime.now(UTC).date()
                store = self._usage()
                cap = self._settings.LLM_DAILY_TOKEN_CAP_PER_USER
                if await store.tokens_used(user_id, day) >= cap:
                    log.info("llm_budget_exceeded", call=name)
                    raise LLMBudgetExceeded(f"daily token cap of {cap} reached")
                data, tok_in, tok_out = await self._post(
                    payload, timeout or self._settings.LLM_TIMEOUT_SECONDS
                )
                # Record before validating: a bad answer still cost tokens.
                await store.record(user_id, day, tok_in, tok_out)
        log.info("llm_call", call=name, tok_in=tok_in, tok_out=tok_out)
        result = LLMResult(_validate(data, schema), tok_in, tok_out)
        if self._settings.LLM_MODE == "live" and self._settings.LLM_RECORD_FIXTURES:
            self._record_fixture(name, payload, result)
        return result

    def _replay(self, name: str, payload: dict[str, Any]) -> tuple[Any, int, int]:
        path = fixture_path(self._fixture_dir, name, request_hash(payload))
        if not path.is_file():
            raise LLMFixtureMissing(
                f"No LLM fixture for call '{name}'. Expected file: {path}. "
                "Record it with LLM_MODE=live LLM_RECORD_FIXTURES=1 against a local "
                "llama-server (see apps/api/README.md)."
            )
        rec = json.loads(path.read_text(encoding="utf-8"))
        usage = rec.get("usage", {})
        return (
            rec["response"],
            int(usage.get("input_tokens", 0)),
            int(usage.get("output_tokens", 0)),
        )

    def _record_fixture(self, name: str, payload: dict[str, Any], result: LLMResult) -> None:
        path = fixture_path(self._fixture_dir, name, request_hash(payload))
        path.parent.mkdir(parents=True, exist_ok=True)
        rec = {
            "response": result.data,
            "usage": {"input_tokens": result.input_tokens, "output_tokens": result.output_tokens},
        }
        path.write_text(json.dumps(rec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    async def _post(self, payload: dict[str, Any], timeout: float) -> tuple[Any, int, int]:
        base = self._settings.LLM_BASE_URL
        if not base:
            raise LLMUnavailable("LLM_BASE_URL is not configured")
        url = f"{base.rstrip('/')}/v1/chat/completions"
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=timeout) as http:
                resp = await http.post(url, json=payload)
        except httpx.TimeoutException as exc:
            raise LLMTimeout(f"LLM call timed out after {timeout:g}s") from exc
        except httpx.HTTPError as exc:
            raise LLMUnavailable(f"LLM server unreachable: {type(exc).__name__}") from exc
        if resp.status_code >= 400:
            raise LLMUnavailable(f"LLM server returned HTTP {resp.status_code}")
        try:
            body = resp.json()
            content = body["choices"][0]["message"]["content"]
            usage = body.get("usage") or {}
            tok_in = int(usage.get("prompt_tokens", 0))
            tok_out = int(usage.get("completion_tokens", 0))
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMSchemaError("LLM response was not a chat completion") from exc
        try:
            data = json.loads(content)
        except (ValueError, TypeError) as exc:
            # Do not echo the content: it may hold sensitive prompt-derived data.
            raise LLMSchemaError("LLM output was not valid JSON") from exc
        return data, tok_in, tok_out


def _validate(data: Any, schema: dict[str, Any]) -> dict[str, Any]:
    try:
        jsonschema.validate(data, schema)
    except jsonschema.ValidationError as exc:
        path = "/".join(str(p) for p in exc.absolute_path) or "(root)"
        raise LLMSchemaError(
            f"LLM output does not match schema at {path}: {exc.validator}"
        ) from exc
    if not isinstance(data, dict):
        raise LLMSchemaError("LLM output is not a JSON object")
    return data
