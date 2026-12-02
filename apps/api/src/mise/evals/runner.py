"""Run the real import flow (`run_import`) over eval links with timing and no database.

Nothing here changes production code: the LLM client is subclassed to time calls and skip the
token budget, and the import repo and ingredient matcher are replaced by no-op fakes. Logs and
result rows never carry captions, transcripts or model output.
"""

import asyncio
import time
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import date, datetime
from typing import Any

import httpx

from mise.config import Settings
from mise.evals.dataset import EvalEntry
from mise.evals.metrics import match_names
from mise.evals.models import CallOutcome, CallStat, LinkResult, Outcome
from mise.extraction.errors import SourceError
from mise.extraction.service import ExtractionDeps, run_import
from mise.extraction.structurer import structure_recipe
from mise.jobs.errors import PermanentJobError, TransientJobError
from mise.jobs.queue import AwaitingInput, Job, JobResult
from mise.llm.client import LLMClient, LLMResult
from mise.llm.errors import (
    LLMBudgetExceeded,
    LLMSchemaError,
    LLMTimeout,
    LLMUnavailable,
)
from mise.llm.usage import UsageStore
from mise.recipes.canonicalize import Candidate
from mise.schemas.recipes import RecipePatch

__all__ = [
    "EVAL_USER",
    "CallStat",
    "EvalLLMClient",
    "LinkResult",
    "NoCacheImportRepo",
    "NullMatcher",
    "classify",
    "eval_settings",
    "run_eval",
    "run_link",
    "served_model",
]

EVAL_USER = uuid.UUID("00000000-0000-0000-0000-00000000e7a1")
WARMUP_TITLE = "Pasta with tomato sauce"
WARMUP_CAPTION = "Boil 8 oz pasta. Simmer 1 can crushed tomatoes with 2 cloves garlic. Combine."

DepsFactory = Callable[[], AbstractAsyncContextManager[tuple[ExtractionDeps, "EvalLLMClient"]]]


class NullUsageStore(UsageStore):
    """No token budget and no database: the eval must never need either."""

    def __init__(self) -> None:  # noqa: D107 - deliberately skips UsageStore.__init__
        pass

    async def tokens_used(self, user_id: uuid.UUID, day: date) -> int:
        return 0

    async def record(
        self, user_id: uuid.UUID, day: date, input_tokens: int, output_tokens: int
    ) -> None:
        return None


class EvalLLMClient(LLMClient):
    """LLMClient that times each call and never touches the usage table."""

    def __init__(
        self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        super().__init__(settings, transport=transport)
        self.calls: list[CallStat] = []

    def _usage(self) -> UsageStore:
        return NullUsageStore()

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
        started = time.perf_counter()
        outcome: CallOutcome = "ok"
        result: LLMResult | None = None
        try:
            result = await super().call(
                name=name,
                user_id=user_id,
                system=system,
                user=user,
                schema=schema,
                max_tokens=max_tokens,
                timeout=timeout,
            )
            return result
        except LLMSchemaError:
            outcome = "schema_error"
            raise
        except LLMTimeout:
            outcome = "timeout"
            raise
        except LLMUnavailable:
            outcome = "unavailable"
            raise
        except LLMBudgetExceeded:
            outcome = "budget"
            raise
        except Exception:
            outcome = "other"
            raise
        finally:
            self.calls.append(
                CallStat(
                    name=name,
                    seconds=time.perf_counter() - started,
                    outcome=outcome,
                    tok_in=result.input_tokens if result else 0,
                    tok_out=result.output_tokens if result else 0,
                )
            )


class NoCacheImportRepo:
    """The extraction flow only reads the draft cache; an eval must always miss it."""

    async def find_cached_result(self, url_hash: str, since: datetime) -> dict[str, Any] | None:
        return None

    async def try_consume_import(self, user_id: uuid.UUID, day: date, limit: int) -> bool:
        raise NotImplementedError

    async def refund_import(self, user_id: uuid.UUID, day: date) -> None:
        raise NotImplementedError

    async def create_succeeded_job(
        self, user_id: uuid.UUID, payload: dict[str, Any], result: dict[str, Any]
    ) -> uuid.UUID:
        raise NotImplementedError

    async def get_job(self, user_id: uuid.UUID, job_id: uuid.UUID) -> Any:
        raise NotImplementedError

    async def submit_text(self, user_id: uuid.UUID, job_id: uuid.UUID, pasted: str) -> Any:
        raise NotImplementedError

    async def confirm(
        self, user_id: uuid.UUID, job_id: uuid.UUID, edits: RecipePatch | None
    ) -> uuid.UUID:
        raise NotImplementedError

    async def cancel(self, user_id: uuid.UUID, job_id: uuid.UUID) -> None:
        raise NotImplementedError


class NullMatcher:
    """Catalog off: every ingredient stays unmatched (no flag in the draft changes)."""

    async def find_exact(self, keys: Any) -> dict[str, uuid.UUID]:
        return {}

    async def find_similar(self, name: str, limit: int = 5) -> list[Candidate]:
        return []


def eval_settings(base_url: str, timeout: float, tier2: bool) -> Settings:
    """Live-model settings that can never write fixtures (that would record real captions)."""
    return Settings(
        LLM_MODE="live",
        LLM_BASE_URL=base_url,
        LLM_TIMEOUT_SECONDS=timeout,
        LLM_RECORD_FIXTURES=False,
        TIER2_ENABLED=tier2,
    )


def served_model(base_url: str) -> str | None:
    """The model id the server reports at /v1/models, or None when it cannot be read."""
    try:
        resp = httpx.get(f"{base_url.rstrip('/')}/v1/models", timeout=5.0)
        resp.raise_for_status()
        model = resp.json()["data"][0]["id"]
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
        return None
    return str(model)


def classify(result: JobResult, exc: BaseException | None) -> tuple[Outcome, str | None]:
    """Map what `run_import` returned or raised to an outcome and a stable error code."""
    if exc is None:
        if isinstance(result, AwaitingInput):
            code = result.error.split(":")[0].strip() if result.error else None
            return ("needs_review" if "draft" in result.result else "needs_paste"), code
        return "usable", None
    if isinstance(exc, SourceError):
        return ("not_a_recipe" if exc.code == "NOT_A_RECIPE" else "failed"), exc.code
    if isinstance(exc, PermanentJobError):
        return "failed", str(exc).split(":")[0].strip() or None
    if isinstance(exc, TransientJobError):
        return "transient", None
    return "crashed", type(exc).__name__


async def run_link(
    entry: EvalEntry,
    deps: ExtractionDeps,
    llm: EvalLLMClient,
    user_id: uuid.UUID = EVAL_USER,
    *,
    catalog: bool = False,
) -> LinkResult:
    """Import one link once (no retry) and describe the outcome."""
    job = Job(
        id=uuid.uuid4(),
        kind="extract_recipe",
        payload={"url": entry.url},
        user_id=user_id,
        attempts=1,
    )
    llm.calls = []
    result: JobResult = None
    error: BaseException | None = None
    started = time.perf_counter()
    try:
        result = await run_import(job, deps)
    except Exception as exc:  # noqa: BLE001 - every failure is a data point, not a crash
        error = exc
    wall = time.perf_counter() - started

    outcome, code = classify(result, error)
    body: dict[str, Any] = {}
    if isinstance(result, dict):
        body = result
    elif isinstance(result, AwaitingInput):
        body = result.result
    draft = body.get("draft")
    row = LinkResult(
        id=entry.id,
        platform=entry.platform,
        expected_is_recipe=entry.is_recipe,
        outcome=outcome,
        error_code=code,
        needs_input=body.get("needs_input"),
        needs_tier2=body.get("needs_tier2"),
        labels=list(entry.ingredients),
        wall_seconds=wall,
        calls=list(llm.calls),
    )
    if isinstance(draft, dict):
        items = draft.get("ingredients") or []
        names = [str(i.get("name") or i.get("raw_text") or "") for i in items]
        row.predicted_names = [n for n in names if n]
        row.tier = body.get("tier")
        row.confidence = body.get("extraction_confidence")
        row.is_recipe_complete = draft.get("is_recipe_complete")
        if catalog:
            row.catalog_total = len(items)
            row.catalog_matched = sum(1 for i in items if i.get("match_status") == "matched")
        if entry.ingredients:
            m = match_names(row.predicted_names, entry.ingredients)
            row.tp, row.fp, row.fn, row.strict_tp = m.tp, m.fp, m.fn, m.strict_tp
    return row


async def _warm_up(llm: EvalLLMClient) -> None:
    """One throwaway call so the first timed link does not pay the model's cold start."""
    try:
        await structure_recipe(
            llm, EVAL_USER, platform="tiktok", title=WARMUP_TITLE, caption=WARMUP_CAPTION
        )
    except Exception:  # noqa: BLE001 - a failed warm-up only means a slower first link
        pass
    llm.calls = []


async def run_eval(
    entries: list[EvalEntry],
    deps_factory: DepsFactory,
    *,
    delay_s: float = 0.0,
    warmup: bool = True,
    catalog: bool = False,
    progress: Callable[[str, str], None] | None = None,
    on_result: Callable[[LinkResult], None] | None = None,
) -> list[LinkResult]:
    """Run links one at a time (llama-server --parallel 1), pausing politely between them."""
    results: list[LinkResult] = []
    async with deps_factory() as (deps, llm):
        if warmup:
            await _warm_up(llm)
        for index, entry in enumerate(entries):
            if index and delay_s > 0:
                await asyncio.sleep(delay_s)
            row = await run_link(entry, deps, llm, catalog=catalog)
            results.append(row)
            if on_result is not None:
                on_result(row)  # e.g. append to a checkpoint file
            if progress is not None:
                progress(row.id, row.outcome)
    return results
