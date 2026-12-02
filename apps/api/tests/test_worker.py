import asyncio
from typing import Any

from job_fakes import FakeQueue
from mise.jobs.errors import PermanentJobError, TransientJobError
from mise.jobs.handlers import HANDLERS, Handler
from mise.jobs.queue import Job
from mise.worker import Worker


async def _run_until(worker: Worker, done: Any, timeout: float = 5.0) -> None:
    task = asyncio.create_task(worker.run())
    async with asyncio.timeout(timeout):
        while not done():
            await asyncio.sleep(0.01)
    worker.stop()
    await asyncio.wait_for(task, timeout)


def test_registered_handlers() -> None:
    assert set(HANDLERS) == {"noop", "extract_recipe", "generate_plan"}


def test_worker_runs_noop_and_shuts_down() -> None:
    async def scenario() -> None:
        q = FakeQueue()
        jid = await q.enqueue("noop", {})
        worker = Worker(q, poll_interval=0.01, reclaim_interval=0.05)
        await _run_until(worker, lambda: q.rows[jid].status == "succeeded")
        assert q.rows[jid].result == {"ok": True}
        assert worker.stopping

    asyncio.run(scenario())


def test_worker_retries_transient_and_fails_permanent() -> None:
    async def scenario() -> None:
        q = FakeQueue()
        t = await q.enqueue("noop", {"behavior": "transient"})
        p = await q.enqueue("noop", {"behavior": "permanent"})
        u = await q.enqueue("mystery", {})
        worker = Worker(q, poll_interval=0.01)
        await _run_until(
            worker,
            lambda: (
                q.rows[p].status == "failed"
                and q.rows[u].status == "failed"
                and q.rows[t].attempts >= 1
                and q.rows[t].status == "queued"
            ),
        )
        assert q.rows[t].error is not None and q.rows[t].error.startswith("TransientJobError")
        assert q.rows[p].error == "PermanentJobError: noop permanent failure"
        assert q.rows[p].attempts == 1
        assert q.rows[u].error is not None and "no handler" in q.rows[u].error

    asyncio.run(scenario())


def test_unexpected_exception_is_permanent_and_timeout_is_transient() -> None:
    async def boom(job: Job) -> None:
        raise ValueError("bug")

    async def slow(job: Job) -> None:
        await asyncio.sleep(10)

    async def scenario() -> None:
        q = FakeQueue()
        a = await q.enqueue("boom", {})
        b = await q.enqueue("slow", {})
        handlers: dict[str, Handler] = {"boom": boom, "slow": slow}
        worker = Worker(q, handlers, poll_interval=0.01, job_timeout=0.05)
        await _run_until(
            worker, lambda: q.rows[a].status == "failed" and q.rows[b].status == "queued"
        )
        assert q.rows[b].error == "job timed out"

    asyncio.run(scenario())


def test_graceful_shutdown_finishes_current_job() -> None:
    async def scenario() -> None:
        q = FakeQueue()
        started = asyncio.Event()
        release = asyncio.Event()

        async def slowish(job: Job) -> dict[str, Any]:
            started.set()
            await release.wait()
            return {"done": True}

        jid = await q.enqueue("slowish", {})
        await q.enqueue("slowish", {})  # must not be started after stop
        worker = Worker(q, {"slowish": slowish}, concurrency=1, poll_interval=0.01)
        task = asyncio.create_task(worker.run())
        await asyncio.wait_for(started.wait(), 2)
        worker.stop()
        await asyncio.sleep(0.05)
        assert not task.done()  # still waiting on the in-flight job
        release.set()
        await asyncio.wait_for(task, 2)
        assert q.rows[jid].status == "succeeded"
        assert sum(r.status == "queued" for r in q.rows.values()) == 1

    asyncio.run(scenario())


def test_concurrency_limit() -> None:
    async def scenario() -> None:
        q = FakeQueue()
        running = 0
        peak = 0

        async def h(job: Job) -> None:
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.05)
            running -= 1

        ids = [await q.enqueue("h", {}) for _ in range(5)]
        worker = Worker(q, {"h": h}, concurrency=2, poll_interval=0.01)
        await _run_until(worker, lambda: all(q.rows[i].status == "succeeded" for i in ids))
        assert peak == 2

    asyncio.run(scenario())


def test_error_types_distinct() -> None:
    assert not issubclass(PermanentJobError, TransientJobError)
