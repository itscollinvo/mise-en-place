"""Real-Postgres tests for the import repo (daily counter, URL-hash cache, owner-only job reads).
Skipped unless DATABASE_URL points at a database with supabase/migrations 0001-0004 applied."""

import asyncio
import os
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from mise.db.engine import to_async_url
from mise.db.imports import SqlImportRepo
from mise.jobs.queue import PgJobQueue

pytestmark = [
    pytest.mark.db,
    pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="DATABASE_URL not set"),
]

DAY = date(2026, 11, 30)


def _run(
    fn: Callable[[async_sessionmaker[AsyncSession], uuid.UUID, uuid.UUID], Awaitable[None]],
) -> None:
    async def wrapper() -> None:
        engine = create_async_engine(
            to_async_url(os.environ["DATABASE_URL"]), connect_args={"statement_cache_size": 0}
        )
        maker = async_sessionmaker(engine, expire_on_commit=False)
        users = [uuid.uuid4(), uuid.uuid4()]
        try:
            async with maker() as s:
                for u in users:
                    await s.execute(text("insert into auth.users (id) values (:u)"), {"u": u})
                    await s.execute(text("insert into public.profiles (id) values (:u)"), {"u": u})
                await s.commit()
            await fn(maker, users[0], users[1])
        finally:
            async with maker() as s:
                await s.execute(text("delete from jobs where user_id = any(:u)"), {"u": users})
                await s.execute(text("delete from auth.users where id = any(:u)"), {"u": users})
                await s.commit()
            await engine.dispose()

    asyncio.run(wrapper())


def test_extract_recipe_is_a_job_kind() -> None:
    async def body(maker: async_sessionmaker[AsyncSession], a: uuid.UUID, _b: uuid.UUID) -> None:
        job_id = await PgJobQueue(maker).enqueue("extract_recipe", {"url": "x"}, user_id=a)
        async with maker() as s:
            kind = await s.scalar(text("select kind::text from jobs where id = :i"), {"i": job_id})
        assert kind == "extract_recipe"

    _run(body)


def test_daily_counter_stops_at_the_limit() -> None:
    async def body(maker: async_sessionmaker[AsyncSession], a: uuid.UUID, b: uuid.UUID) -> None:
        async with maker() as s:
            repo = SqlImportRepo(s)
            assert [await repo.try_consume_import(a, DAY, 3) for _ in range(4)] == [
                True,
                True,
                True,
                False,
            ]
            assert await repo.try_consume_import(a, DAY + timedelta(days=1), 3)
            assert await repo.try_consume_import(b, DAY, 3)
            await repo.refund_import(a, DAY)
            assert await repo.try_consume_import(a, DAY, 3)
            n = await s.scalar(
                text("select imports from usage_counters where user_id = :u and day = :d"),
                {"u": a, "d": DAY},
            )
            assert n == 3

    _run(body)


def test_cache_is_shared_windowed_and_ignores_copies() -> None:
    async def body(maker: async_sessionmaker[AsyncSession], a: uuid.UUID, b: uuid.UUID) -> None:
        h = uuid.uuid4().hex + uuid.uuid4().hex
        payload = {"url": "https://www.tiktok.com/@c/video/1", "url_hash": h}
        original = {"draft": {"title": "t"}, "cached": False, "tier": 1}
        async with maker() as s:
            repo = SqlImportRepo(s)
            since = datetime.now(UTC) - timedelta(days=90)
            assert await repo.find_cached_result(h, since) is None
            await repo.create_succeeded_job(a, payload, original)
            # Another user's copy must not extend the window or be served as a source.
            await repo.create_succeeded_job(b, payload, {**original, "cached": True})
            hit = await repo.find_cached_result(h, since)
            assert hit == original
            assert await repo.find_cached_result(h, datetime.now(UTC) + timedelta(days=1)) is None

    _run(body)


def test_job_reads_are_owner_only_and_extraction_only() -> None:
    async def body(maker: async_sessionmaker[AsyncSession], a: uuid.UUID, b: uuid.UUID) -> None:
        async with maker() as s:
            repo = SqlImportRepo(s)
            jid = await repo.create_succeeded_job(a, {"url_hash": "h"}, {"draft": {"title": "t"}})
            row = await repo.get_job(a, jid)
            assert row is not None and row.status == "succeeded" and row.result is not None
            assert await repo.get_job(b, jid) is None
        noop = await PgJobQueue(maker).enqueue("noop", {}, user_id=a)
        async with maker() as s:
            assert await SqlImportRepo(s).get_job(a, noop) is None

    _run(body)
