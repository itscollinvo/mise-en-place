import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

from mise.config import Settings
from mise.llm.client import FIXTURE_DIR, LLMClient, build_payload, fixture_path, request_hash
from mise.llm.errors import (
    LLMBudgetExceeded,
    LLMFixtureMissing,
    LLMSchemaError,
    LLMTimeout,
)

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


USER = uuid.UUID("11111111-1111-1111-1111-111111111111")

# The tiny structuring call that the checked-in fixtures were recorded for.
TINY_SYSTEM = "Extract the recipe title. Answer only with JSON."
TINY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"is_recipe": {"type": "boolean"}, "title": {"type": "string"}},
    "required": ["is_recipe", "title"],
    "additionalProperties": False,
}
TINY_USERS = ["Garlic noodles: boil noodles, toss with garlic butter.", "Click to subscribe!"]


def tiny_kwargs(user: str = TINY_USERS[0]) -> dict[str, Any]:
    return {
        "name": "structure_tiny",
        "user_id": USER,
        "system": TINY_SYSTEM,
        "user": user,
        "schema": TINY_SCHEMA,
        "max_tokens": 50,
    }


def settings(**kw: Any) -> Settings:
    base: dict[str, Any] = {"LLM_MODE": "live", "LLM_BASE_URL": "http://llm.test"}
    return Settings(_env_file=None, **{**base, **kw})  # type: ignore[call-arg]


def completion(content: str, tin: int = 10, tout: int = 5) -> dict[str, Any]:
    return {
        "choices": [{"message": {"content": content}}],
        "usage": {"prompt_tokens": tin, "completion_tokens": tout},
    }


class FakeSession:
    """Stands in for AsyncSession: serves one stored total and applies recorded inserts."""

    def __init__(self, store: dict[str, int]) -> None:
        self.store = store

    async def scalar(self, _stmt: Any) -> int:
        return self.store["in"] + self.store["out"]

    async def execute(self, stmt: Any) -> None:
        params = stmt.compile().params
        self.store["in"] += params["llm_input_tokens"]
        self.store["out"] += params["llm_output_tokens"]
        self.store["writes"] += 1
        self.store["user_id"] = params["user_id"]

    async def commit(self) -> None:
        pass


def fake_db(used_in: int = 0, used_out: int = 0) -> tuple[dict[str, Any], Any]:
    store: dict[str, Any] = {"in": used_in, "out": used_out, "writes": 0}

    @asynccontextmanager
    async def factory() -> AsyncIterator[Any]:
        yield FakeSession(store)

    return store, factory


def mock_transport(
    handler: Any,
) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


# --- fixture mode ---


@pytest.mark.parametrize("user,title", [(TINY_USERS[0], "Garlic noodles"), (TINY_USERS[1], "")])
async def test_fixture_mode_replays_checked_in_fixture(user: str, title: str) -> None:
    def boom(_req: httpx.Request) -> httpx.Response:
        raise AssertionError("fixture mode must not open a connection")

    client = LLMClient(settings(LLM_MODE="fixture"), transport=mock_transport(boom))
    result = await client.call(**tiny_kwargs(user))
    assert result.data["title"] == title
    assert result.data["is_recipe"] is (user == TINY_USERS[0])
    assert result.input_tokens > 0


async def test_fixture_mode_missing_fixture_names_file() -> None:
    client = LLMClient(settings(LLM_MODE="fixture"))
    kwargs = tiny_kwargs("never recorded")
    with pytest.raises(LLMFixtureMissing) as exc:
        await client.call(**kwargs)
    payload = build_payload(
        system=TINY_SYSTEM,
        user="never recorded",
        schema=TINY_SCHEMA,
        schema_name="structure_tiny",
        max_tokens=50,
    )
    expected = fixture_path(FIXTURE_DIR, "structure_tiny", request_hash(payload))
    assert str(expected) in str(exc.value)


# --- live mode (mock transport only) ---


async def test_live_sends_schema_prefix_and_cap() -> None:
    seen: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/v1/chat/completions"
        seen.append(json.loads(req.content))
        return httpx.Response(200, json=completion('{"is_recipe": true, "title": "T"}'))

    _, factory = fake_db()
    client = LLMClient(settings(), session_factory=factory, transport=mock_transport(handler))
    result = await client.call(**tiny_kwargs())
    body = seen[0]
    assert result.data == {"is_recipe": True, "title": "T"}
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["schema"] == TINY_SCHEMA
    assert body["messages"][0] == {"role": "system", "content": TINY_SYSTEM}
    assert body["max_tokens"] == 50


async def test_schema_mismatch_raises_and_still_records_tokens() -> None:
    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=completion('{"is_recipe": "yes"}', 30, 7))

    store, factory = fake_db()
    client = LLMClient(settings(), session_factory=factory, transport=mock_transport(handler))
    with pytest.raises(LLMSchemaError):
        await client.call(**tiny_kwargs())
    assert (store["in"], store["out"]) == (30, 7)


async def test_non_json_output_is_schema_error() -> None:
    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=completion("not json"))

    _, factory = fake_db()
    client = LLMClient(settings(), session_factory=factory, transport=mock_transport(handler))
    with pytest.raises(LLMSchemaError):
        await client.call(**tiny_kwargs())


async def test_budget_exceeded_blocks_call() -> None:
    calls = 0

    def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=completion("{}"))

    store, factory = fake_db(used_in=150, used_out=50)
    client = LLMClient(
        settings(LLM_DAILY_TOKEN_CAP_PER_USER=200),
        session_factory=factory,
        transport=mock_transport(handler),
    )
    with pytest.raises(LLMBudgetExceeded):
        await client.call(**tiny_kwargs())
    assert calls == 0
    assert store["writes"] == 0


async def test_default_cap_is_200k() -> None:
    assert settings().LLM_DAILY_TOKEN_CAP_PER_USER == 200_000


async def test_token_usage_recorded_and_accumulates() -> None:
    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=completion('{"is_recipe": true, "title": "T"}', 100, 20))

    store, factory = fake_db(used_in=5, used_out=1)
    client = LLMClient(settings(), session_factory=factory, transport=mock_transport(handler))
    result = await client.call(**tiny_kwargs())
    assert (result.input_tokens, result.output_tokens) == (100, 20)
    assert (store["in"], store["out"], store["writes"]) == (105, 21, 1)
    assert store["user_id"] == USER


async def test_timeout_is_clear_error() -> None:
    def handler(_req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    store, factory = fake_db()
    client = LLMClient(settings(), session_factory=factory, transport=mock_transport(handler))
    with pytest.raises(LLMTimeout, match="timed out"):
        await client.call(**tiny_kwargs(), timeout=1)
    assert store["writes"] == 0


async def test_semaphore_serializes_concurrent_calls() -> None:
    active = 0
    max_active = 0

    async def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.02)
        active -= 1
        return httpx.Response(200, json=completion('{"is_recipe": true, "title": "T"}'))

    _, factory = fake_db()
    client = LLMClient(settings(), session_factory=factory, transport=mock_transport(handler))
    await asyncio.gather(*(client.call(**tiny_kwargs()) for _ in range(3)))
    assert max_active == 1


async def test_logs_never_contain_prompt_or_response(caplog: pytest.LogCaptureFixture) -> None:
    from mise.log import configure_logging

    configure_logging()
    caplog.set_level("INFO")

    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=completion('{"is_recipe": true, "title": "SECRETRESP"}'))

    _, factory = fake_db()
    client = LLMClient(settings(), session_factory=factory, transport=mock_transport(handler))
    await client.call(**{**tiny_kwargs(), "user": "SECRETPROMPT peanut"})
    err = caplog.text
    assert "llm_call" in err
    assert "SECRETPROMPT" not in err
    assert "SECRETRESP" not in err


def test_fixture_dir_exists() -> None:
    assert Path(FIXTURE_DIR).is_dir()
