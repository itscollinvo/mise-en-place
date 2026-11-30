"""Real-Postgres tests for import quotas, caching, and owner-scoped state transitions."""

import asyncio
import os
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from extraction_samples import RESPONSES
from import_fakes import FakeMatcher
from mise.db.engine import to_async_url
from mise.db.imports import SqlImportRepo, text_payload
from mise.db.recipes import SqlRecipeRepo
from mise.errors import ApiError
from mise.extraction.service import build_draft
from mise.extraction.urls import normalize_url
from mise.jobs.queue import AwaitingInput, PgJobQueue
from mise.schemas.recipes import RecipePatch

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


def test_confirmed_url_cache_copies_draft_without_sharing_recipe_id() -> None:
    async def body(maker: async_sessionmaker[AsyncSession], a: uuid.UUID, b: uuid.UUID) -> None:
        source = normalize_url("https://recipes.example/soup")
        payload = {"url": source.url, "url_hash": source.url_hash}
        draft = await build_draft(RESPONSES["tiktok"], FakeMatcher())
        result = {
            "draft": draft.model_dump(mode="json"),
            "source_url": source.url,
            "tier": 1,
            "needs_input": False,
            "needs_tier2": False,
        }
        async with maker() as s:
            repo = SqlImportRepo(s)
            original_job = await repo.create_succeeded_job(a, payload, result)
            original_recipe = await repo.confirm(a, original_job, None)
            hit = await repo.find_cached_result(
                source.url_hash, datetime.now(UTC) - timedelta(days=1)
            )
            assert hit == result
            copied_job = await repo.create_succeeded_job(b, payload, {**hit, "cached": True})
            copied_recipe = await repo.confirm(b, copied_job, None)
            assert copied_recipe != original_recipe
            recipes = SqlRecipeRepo(s)
            assert await recipes.get(b, original_recipe) is None
            copied = await recipes.get(b, copied_recipe)
            assert copied and copied.source_type == "url" and copied.source_url == source.url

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


def test_same_job_resumes_and_concurrent_confirmation_commits_one_recipe() -> None:
    async def body(maker: async_sessionmaker[AsyncSession], a: uuid.UUID, b: uuid.UUID) -> None:
        queue = PgJobQueue(maker)
        source = normalize_url("https://www.tiktok.com/@chef/video/123")
        payload = {"url": source.url, "url_hash": source.url_hash}
        job_id = await queue.enqueue("extract_recipe", payload, user_id=a)
        first = await queue.claim_next("initial")
        assert first is not None and first.id == job_id
        draft = await build_draft(RESPONSES["tiktok"], FakeMatcher())
        result = {
            "source_url": source.url,
            "platform": source.platform,
            "author_handle": "chef",
            "draft": draft.model_dump(mode="json"),
            "tier": 1,
        }
        async with maker() as s:
            with pytest.raises(ApiError) as busy:
                await SqlImportRepo(s).submit_text(a, job_id, "Recipe")
            assert busy.value.status_code == 409
        await queue.complete(job_id, AwaitingInput(result), claimed_at=first.claimed_at)
        assert await queue.claim_next("other") is None

        async with maker() as s:
            repo = SqlImportRepo(s)
            row = await repo.get_job(a, job_id)
            assert row is not None and row.status == "needs_input" and row.result == result
            for mutation in (
                lambda: repo.submit_text(b, job_id, "Recipe"),
                lambda: repo.confirm(b, job_id, None),
                lambda: repo.cancel(b, job_id),
            ):
                with pytest.raises(ApiError) as missing:
                    await mutation()
                assert missing.value.status_code == 404

        async def submit(pasted: str) -> None:
            async with maker.begin() as s:
                row = await SqlImportRepo(s).submit_text(a, job_id, pasted)
                assert row.id == job_id and row.status == "queued" and row.text_submitted

        await asyncio.gather(submit("Recipe"), submit("Recipe"))
        async with maker() as s:
            with pytest.raises(ApiError) as busy:
                await SqlImportRepo(s).submit_text(a, job_id, "Different text")
            assert busy.value.status_code == 409
        resumed = await queue.claim_next("resumed")
        assert resumed is not None and resumed.id == job_id and resumed.attempts == 1
        assert resumed.payload == {
            "url": source.url,
            "author_handle": "chef",
            **text_payload("Recipe"),
        }

        # A previous lease cannot finish or fail the resumed attempt, even with the same attempt no.
        await queue.complete(job_id, {"draft": {}}, claimed_at=first.claimed_at)
        assert await queue.fail(job_id, "stale", claimed_at=first.claimed_at) == "ignored"
        assert (
            await queue.fail(job_id, "model unavailable", claimed_at=resumed.claimed_at)
            == "retried"
        )
        async with maker.begin() as s:
            await s.execute(
                text("update jobs set run_after = now() where id = :id"), {"id": job_id}
            )
        retry = await queue.claim_next("retry")
        assert retry is not None and retry.id == job_id and retry.attempts == 2
        assert retry.payload["user_text"] == "Recipe"
        await queue.complete(job_id, {**result, "tier": 3}, claimed_at=retry.claimed_at)

        async def confirm(edits: RecipePatch) -> uuid.UUID:
            async with maker.begin() as s:
                return await SqlImportRepo(s).confirm(a, job_id, edits)

        one, two = await asyncio.gather(
            confirm(RecipePatch(title="Edited one")), confirm(RecipePatch(title="Edited two"))
        )
        assert one == two
        assert await confirm(RecipePatch(title="Replay")) == one
        async with maker() as s:
            repo = SqlImportRepo(s)
            row = await repo.get_job(a, job_id)
            assert row and row.status == "succeeded" and row.result["recipe_id"] == str(one)
            assert (
                await repo.find_cached_result(
                    source.url_hash, datetime.now(UTC) - timedelta(days=1)
                )
                is None
            )
            stored = await SqlRecipeRepo(s).get(a, one)
            assert stored and stored.title in {"Edited one", "Edited two"}
            assert stored.source_type == "video" and stored.source_url == source.url
            assert stored.author_handle == "chef" and stored.platform == "tiktok"
            assert len(stored.ingredients) == len(draft.ingredients)
            assert len(stored.steps) == len(draft.steps)
            assert await SqlRecipeRepo(s).get(b, one) is None
            count = await s.scalar(
                text("select count(*) from recipes where user_id = :u"), {"u": a}
            )
            assert count == 1
            assert (
                await s.scalar(
                    text("select payload->>'user_text' from jobs where id = :id"), {"id": job_id}
                )
                is None
            )

    _run(body)


def test_incomplete_text_can_be_edited_and_waiting_jobs_can_expire_or_cancel() -> None:
    async def body(maker: async_sessionmaker[AsyncSession], a: uuid.UUID, _b: uuid.UUID) -> None:
        queue = PgJobQueue(maker)

        async def waiting_job() -> uuid.UUID:
            job_id = await queue.enqueue("extract_recipe", text_payload("Pasted text"), user_id=a)
            job = await queue.claim_next("worker")
            assert job and job.id == job_id
            await queue.complete(job_id, AwaitingInput({"tier": 3}), claimed_at=job.claimed_at)
            return job_id

        job_id = await waiting_job()
        async with maker() as s:
            with pytest.raises(ApiError) as incomplete:
                await SqlImportRepo(s).confirm(a, job_id, RecipePatch(title="Too few fields"))
            assert incomplete.value.status_code == 422
        async with maker() as s:
            recipe_id = await SqlImportRepo(s).confirm(
                a,
                job_id,
                RecipePatch.model_validate(
                    {
                        "title": "Oats",
                        "ingredients": [{"raw_text": "oats", "qty": 1, "unit": "cup"}],
                        "steps": [{"text": "Cook the oats."}],
                    }
                ),
            )
            recipe = await SqlRecipeRepo(s).get(a, recipe_id)
            assert recipe and recipe.source_type == "manual" and recipe.source_url is None

        cancelled, expired = await waiting_job(), await waiting_job()
        async with maker.begin() as s:
            await s.execute(
                text("update jobs set run_after = now() - interval '8 days' where id = :id"),
                {"id": expired},
            )
        async with maker() as s:
            repo = SqlImportRepo(s)
            await repo.cancel(a, cancelled)
            await repo.cancel(a, cancelled)
            for job_id in (cancelled, expired):
                row = await repo.get_job(a, job_id)
                assert row and row.status == "cancelled"
                with pytest.raises(ApiError) as conflict:
                    await repo.submit_text(a, job_id, "Late text")
                assert conflict.value.status_code == 409
        await queue.reclaim_expired()
        async with maker() as s:
            assert (
                await s.scalar(text("select status from jobs where id = :id"), {"id": expired})
                == "cancelled"
            )

    _run(body)
