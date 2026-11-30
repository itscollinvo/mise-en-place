"""Real-Postgres tests for the queue. Skipped unless DATABASE_URL points at a database with
supabase/migrations applied (including 0003)."""

import asyncio
import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from mise.db.engine import to_async_url
from mise.jobs.queue import PgJobQueue

pytestmark = [
    pytest.mark.db,
    pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="DATABASE_URL not set"),
]


def _run(fn):  # type: ignore[no-untyped-def]
    async def wrapper():  # type: ignore[no-untyped-def]
        engine = create_async_engine(
            to_async_url(os.environ["DATABASE_URL"]), connect_args={"statement_cache_size": 0}
        )
        try:
            maker = async_sessionmaker(engine, expire_on_commit=False)
            await fn(maker)
        finally:
            await engine.dispose()

    asyncio.run(wrapper())


async def _row(maker, job_id):  # type: ignore[no-untyped-def]
    async with maker() as s:
        res = await s.execute(text("select * from jobs where id = :i"), {"i": job_id})
        return res.mappings().one()


async def _cleanup(maker, ids):  # type: ignore[no-untyped-def]
    async with maker.begin() as s:
        await s.execute(text("delete from jobs where id = any(:ids)"), {"ids": list(ids)})


def test_skip_locked_never_double_claims() -> None:
    async def scenario(maker):  # type: ignore[no-untyped-def]
        q = PgJobQueue(maker)
        ids = {await q.enqueue("noop", {"i": i}) for i in range(30)}
        claimed: list[uuid.UUID] = []

        async def claimer(name: str) -> None:
            while (job := await q.claim_next(name)) is not None:
                claimed.append(job.id)

        try:
            await asyncio.gather(*(claimer(f"w{n}") for n in range(6)))
            mine = [c for c in claimed if c in ids]
            assert len(claimed) == len(set(claimed))
            assert set(mine) == ids
        finally:
            await _cleanup(maker, ids)

    _run(scenario)


def test_lifecycle_retry_permanent_and_complete() -> None:
    async def scenario(maker):  # type: ignore[no-untyped-def]
        q = PgJobQueue(maker, max_attempts=2)
        a = await q.enqueue("noop", {"x": 1}, run_after=datetime.now(UTC) - timedelta(hours=1))
        b = await q.enqueue("noop", {}, run_after=datetime.now(UTC) - timedelta(hours=1))
        try:
            job = await q.claim_next("w")
            while job is not None and job.id not in (a, b):
                job = await q.claim_next("w")
            assert job is not None
            first, other = (a, b) if job.id == a else (b, a)
            assert await q.fail(first, "TransientJobError: x") == "retried"
            row = await _row(maker, first)
            assert row["status"] == "queued" and row["run_after"] > datetime.now(UTC)
            await q.complete(first, {"ok": True})  # not running: ignored
            assert (await _row(maker, first))["status"] == "queued"

            await q.claim_next("w")
            assert (await _row(maker, other))["status"] in ("running", "queued")
            async with maker.begin() as s:
                await s.execute(
                    text("update jobs set status='running', attempts=1 where id=:i"), {"i": other}
                )
            assert await q.fail(other, "PermanentJobError: nope", permanent=True) == "failed"
            row = await _row(maker, other)
            assert row["status"] == "failed" and row["done"] and row["error"].startswith("Perm")

            async with maker.begin() as s:
                await s.execute(
                    text("update jobs set status='running', attempts=1 where id=:i"), {"i": first}
                )
            await q.complete(first, {"ok": True})
            row = await _row(maker, first)
            assert row["status"] == "succeeded" and row["result"] == {"ok": True}
        finally:
            await _cleanup(maker, (a, b))

    _run(scenario)


def test_expired_lease_is_reclaimed() -> None:
    async def scenario(maker):  # type: ignore[no-untyped-def]
        q = PgJobQueue(maker, max_attempts=3, lease_seconds=300)
        jid = await q.enqueue("noop", {}, run_after=datetime.now(UTC) - timedelta(hours=1))
        try:
            async with maker.begin() as s:
                await s.execute(
                    text(
                        "update jobs set status='running', attempts=1, "
                        "lease_expires_at = now() - interval '1 minute' where id=:i"
                    ),
                    {"i": jid},
                )
            requeued, _ = await q.reclaim_expired()
            assert requeued >= 1
            assert (await _row(maker, jid))["status"] == "queued"
        finally:
            await _cleanup(maker, (jid,))

    _run(scenario)


def test_insert_fires_jobs_new_notification() -> None:
    async def scenario(maker):  # type: ignore[no-untyped-def]
        import asyncpg

        dsn = os.environ["DATABASE_URL"].replace("+asyncpg", "")
        conn = await asyncpg.connect(dsn)
        got = asyncio.Event()
        await conn.add_listener("jobs_new", lambda *a: got.set())
        q = PgJobQueue(maker)
        jid = await q.enqueue("noop", {})
        try:
            await asyncio.wait_for(got.wait(), 3)
        finally:
            await conn.close()
            await _cleanup(maker, (jid,))

    _run(scenario)
