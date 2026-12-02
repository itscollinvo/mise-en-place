"""Eval runner: outcome classification and the real import flow against a mocked model server."""

import asyncio
import json
import uuid
from contextlib import asynccontextmanager
from typing import Any

import httpx
import structlog.testing

from extraction_samples import RESPONSES, SAMPLES
from import_fakes import FakeFetchers, metadata, public_dns
from mise.evals.dataset import EvalEntry
from mise.evals.models import LinkResult
from mise.evals.runner import (
    EVAL_USER,
    EvalLLMClient,
    NoCacheImportRepo,
    NullMatcher,
    NullUsageStore,
    classify,
    eval_settings,
    run_eval,
    run_link,
)
from mise.extraction.errors import SourceError
from mise.extraction.service import ExtractionDeps
from mise.jobs.errors import PermanentJobError, TransientJobError
from mise.jobs.queue import AwaitingInput

ENTRY = EvalEntry(
    id="tt-01",
    status="verified",
    platform="tiktok",
    url="https://www.tiktok.com/@chef/video/123",
    is_recipe=True,
    ingredients=("spaghetti", "butter", "garlic", "parmesan", "olive oil"),
)


def completion(data: dict[str, Any]) -> dict[str, Any]:
    return {
        "choices": [{"message": {"content": json.dumps(data)}}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 22},
    }


def setup(handler: Any) -> tuple[ExtractionDeps, EvalLLMClient]:
    settings = eval_settings("http://llm.test", 30.0, False)
    llm = EvalLLMClient(settings, transport=httpx.MockTransport(handler))
    sample = SAMPLES["tiktok"]
    fetchers = FakeFetchers(meta=metadata(sample["title"], sample["caption"]))
    deps = ExtractionDeps(
        repo=NoCacheImportRepo(),
        matcher=NullMatcher(),
        llm=llm,
        fetch_metadata=fetchers.fetch_metadata,
        fetch_transcript=fetchers.fetch_transcript,
        resolver=public_dns,
    )
    return deps, llm


def test_classify_every_branch() -> None:
    assert classify({"draft": {}}, None) == ("usable", None)
    review = AwaitingInput({"draft": {}}, "MORE_TEXT_NEEDED: Paste recipe text")
    assert classify(review, None) == ("needs_review", "MORE_TEXT_NEEDED")
    paste = AwaitingInput({"needs_input": True}, "STRUCTURING_FAILED: Could not structure")
    assert classify(paste, None) == ("needs_paste", "STRUCTURING_FAILED")
    assert classify(AwaitingInput({}), None) == ("needs_paste", None)
    assert classify(None, SourceError("NOT_A_RECIPE", "no")) == ("not_a_recipe", "NOT_A_RECIPE")
    assert classify(None, SourceError("INVALID_JOB", "no")) == ("failed", "INVALID_JOB")
    assert classify(None, PermanentJobError("STRUCTURING_FAILED: x")) == (
        "failed",
        "STRUCTURING_FAILED",
    )
    assert classify(None, TransientJobError("down")) == ("transient", None)
    assert classify(None, KeyError("secret caption text")) == ("crashed", "KeyError")


def test_eval_settings_force_live_and_no_recording() -> None:
    s = eval_settings("http://x", 12.0, False)
    assert (s.LLM_MODE, s.LLM_RECORD_FIXTURES, s.TIER2_ENABLED) == ("live", False, False)
    assert (s.LLM_BASE_URL, s.LLM_TIMEOUT_SECONDS) == ("http://x", 12.0)


def test_null_usage_store_needs_no_database() -> None:
    store = NullUsageStore()

    async def go() -> int:
        await store.record(EVAL_USER, __import__("datetime").date.today(), 1, 2)
        return await store.tokens_used(EVAL_USER, __import__("datetime").date.today())

    assert asyncio.run(go()) == 0
    assert isinstance(EvalLLMClient(eval_settings("http://x", 1, False))._usage(), NullUsageStore)


def test_run_link_end_to_end_usable() -> None:
    deps, llm = setup(lambda _req: httpx.Response(200, json=completion(RESPONSES["tiktok"])))
    with structlog.testing.capture_logs() as logs:
        row = asyncio.run(run_link(ENTRY, deps, llm))
    assert row.outcome == "usable" and row.tier == 1 and row.error_code is None
    assert row.predicted_names == ["spaghetti", "butter", "garlic", "parmesan"]
    # labels: 4 of the 5 are predicted; "olive oil" is missed
    assert (row.tp, row.fp, row.fn) == (4, 0, 1)
    assert len(row.calls) == 1 and row.calls[0].outcome == "ok"
    assert (row.calls[0].tok_in, row.calls[0].tok_out) == (11, 22)
    assert row.wall_seconds > 0 and row.catalog_total is None

    caption = SAMPLES["tiktok"]["caption"]
    blob = json.dumps(logs, default=str) + to_json_row(row)
    assert "melt the butter with garlic" not in blob
    assert caption.splitlines()[0] not in blob
    assert "Boil the noodles" not in to_json_row(row)  # no step text either


def to_json_row(row: LinkResult) -> str:
    from dataclasses import asdict

    return json.dumps(asdict(row))


def test_run_link_invalid_json_needs_paste() -> None:
    body = {"choices": [{"message": {"content": "not json"}}]}
    deps, llm = setup(lambda _req: httpx.Response(200, json=body))
    row = asyncio.run(run_link(ENTRY, deps, llm))
    assert (row.outcome, row.error_code) == ("needs_paste", "STRUCTURING_FAILED")
    assert [c.outcome for c in row.calls] == ["schema_error"]


def test_run_link_server_error_is_transient_and_not_retried() -> None:
    hits: list[int] = []

    def handler(_req: httpx.Request) -> httpx.Response:
        hits.append(1)
        return httpx.Response(500)

    deps, llm = setup(handler)
    row = asyncio.run(run_link(ENTRY, deps, llm))
    assert row.outcome == "transient"
    assert [c.outcome for c in row.calls] == ["unavailable"]
    assert len(hits) == 1


def test_run_link_non_recipe_answer() -> None:
    data = {**RESPONSES["tiktok"], "is_recipe": False}
    deps, llm = setup(lambda _req: httpx.Response(200, json=completion(data)))
    row = asyncio.run(run_link(ENTRY, deps, llm))
    assert (row.outcome, row.error_code) == ("not_a_recipe", "NOT_A_RECIPE")


def test_run_eval_warms_up_untimed_and_runs_in_order() -> None:
    deps, llm = setup(lambda _req: httpx.Response(200, json=completion(RESPONSES["tiktok"])))
    progress: list[tuple[str, str]] = []

    @asynccontextmanager
    async def factory() -> Any:
        yield deps, llm

    second = EvalEntry("tt-02", "verified", "tiktok", ENTRY.url, True, ("garlic",))
    rows = asyncio.run(
        run_eval(
            [ENTRY, second],
            factory,
            delay_s=0,
            warmup=True,
            progress=lambda i, o: progress.append((i, o)),
        )
    )
    assert [r.id for r in rows] == ["tt-01", "tt-02"]
    assert all(len(r.calls) == 1 for r in rows)  # the warm-up call is not counted
    assert progress == [("tt-01", "usable"), ("tt-02", "usable")]
    assert isinstance(uuid.UUID(str(EVAL_USER)), uuid.UUID)
