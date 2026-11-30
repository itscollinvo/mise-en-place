import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from job_fakes import FakeQueue
from mise.jobs.rules import (
    FailureDecision,
    backoff_seconds,
    decide_failure,
    lease_expired,
    reclaim_action,
)


def test_backoff_math() -> None:
    assert [backoff_seconds(n) for n in (1, 2, 3, 4)] == [20, 40, 80, 160]


def test_transient_retries_until_max_attempts() -> None:
    assert decide_failure(1, 5, permanent=False) == FailureDecision("retry", 20)
    assert decide_failure(4, 5, permanent=False) == FailureDecision("retry", 160)
    assert decide_failure(5, 5, permanent=False).action == "fail"


def test_permanent_never_retries() -> None:
    assert decide_failure(1, 5, permanent=True).action == "fail"


def test_lease_expiry_rule() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    assert not lease_expired(None, now)
    assert not lease_expired(now + timedelta(seconds=1), now)
    assert lease_expired(now - timedelta(seconds=1), now)
    assert reclaim_action(2, 5) == "requeue"
    assert reclaim_action(5, 5) == "fail"


def test_fake_queue_retry_flow_with_backoff() -> None:
    async def scenario() -> None:
        q = FakeQueue(max_attempts=3)
        jid = await q.enqueue("noop", {})
        job = await q.claim_next("w")
        assert job is not None and job.attempts == 1
        assert await q.fail(jid, "boom") == "retried"
        assert await q.claim_next("w") is None  # backing off
        q.advance(20)
        job = await q.claim_next("w")
        assert job is not None and job.attempts == 2
        assert await q.fail(jid, "boom") == "retried"
        q.advance(40)
        job = await q.claim_next("w")
        assert job is not None and job.attempts == 3
        assert await q.fail(jid, "boom") == "failed"
        assert q.rows[jid].status == "failed"
        assert q.rows[jid].error == "boom"

    asyncio.run(scenario())


def test_fake_queue_permanent_failure_stores_error() -> None:
    async def scenario() -> None:
        q = FakeQueue()
        jid = await q.enqueue("noop", {})
        await q.claim_next("w")
        assert await q.fail(jid, "PermanentJobError: private video", permanent=True) == "failed"
        assert q.rows[jid].error == "PermanentJobError: private video"
        q.advance(10_000)
        assert await q.claim_next("w") is None

    asyncio.run(scenario())


def test_crashed_worker_job_returns_to_queue_after_lease() -> None:
    async def scenario() -> None:
        q = FakeQueue(max_attempts=2, lease_seconds=300)
        jid = await q.enqueue("noop", {})
        assert await q.claim_next("crashed") is not None
        assert await q.claim_next("other") is None  # lease still live
        q.advance(301)
        assert await q.reclaim_expired() == (1, 0)
        job = await q.claim_next("other")
        assert job is not None and job.attempts == 2
        q.advance(301)  # crashes again, attempts exhausted
        assert await q.reclaim_expired() == (0, 1)
        assert q.rows[jid].status == "failed"

    asyncio.run(scenario())


@pytest.mark.parametrize("n", [1, 2])
def test_claim_is_exclusive_in_fake(n: int) -> None:
    async def scenario() -> None:
        q = FakeQueue()
        await q.enqueue("noop", {})
        first = await q.claim_next("a")
        second = await q.claim_next("b")
        assert first is not None and second is None

    asyncio.run(scenario())
