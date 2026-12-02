"""Real-Postgres tests for plans: the whole profile-to-ready-plan path through the API and the job.

Skipped unless DATABASE_URL points at a database with supabase/migrations and supabase/seed.sql
applied. The LLM runs in fixture mode (pytest sets LLM_MODE=fixture) and no `plan_notes` fixture
exists, so the notes call fails and the plan carries the template notes: the failed-LLM path.
"""

import asyncio
import json
import os
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from mise.auth import current_user
from mise.db.engine import to_async_url
from mise.db.plans import SqlPlanRepo
from mise.db.recipes import ResolvedIngredient, SqlRecipeRepo
from mise.db.session import get_session
from mise.jobs.queue import Job
from mise.main import create_app
from mise.planner.handler import run_generate_plan
from mise.schemas.recipes import IngredientIn, RecipeCreate, StepIn

pytestmark = [
    pytest.mark.db,
    pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="DATABASE_URL not set"),
]

Maker = async_sessionmaker[AsyncSession]
_TODAY = datetime.now(UTC).date()
WEEK = _TODAY - timedelta(days=_TODAY.weekday())  # the API only plans nearby weeks

# (title, cuisine, primary flavor, texture, leftover role, [(ingredient, qty, unit)])
LIBRARY: list[tuple[str, str, str, str, str | None, list[tuple[str, str, str]]]] = [
    ("Chicken tacos", "mexican", "spicy", "crispy", "consumes",
     [("chicken breast", "1", "lb"), ("flour tortilla", "8", "each"), ("lime", "2", "each"),
      ("cumin", "0.5", "oz")]),
    ("Black bean chili", "mexican", "savory", "saucy", None,
     [("black bean", "30", "oz"), ("canned diced tomato", "29", "oz"),
      ("yellow onion", "0.5", "lb"), ("cumin", "0.5", "oz")]),
    ("Lime cilantro rice bowl", "mexican", "tangy", "tender", None,
     [("white rice", "1", "lb"), ("lime", "3", "each"), ("cilantro", "1", "bunch"),
      ("black bean", "15", "oz")]),
    ("Basil beef", "thai", "spicy", "crispy", None,
     [("ground beef", "1", "lb"), ("white rice", "0.75", "lb"), ("soy sauce", "2", "tbsp"),
      ("garlic", "3", "each")]),
    ("Garlic noodles", "thai", "savory", "chewy", None,
     [("spaghetti", "12", "oz"), ("soy sauce", "3", "tbsp"), ("garlic", "4", "each"),
      ("green onion", "1", "bunch")]),
    ("Ginger tofu", "thai", "umami", "saucy", None,
     [("tofu", "14", "oz"), ("ginger", "0.1", "lb"), ("soy sauce", "2", "tbsp"),
      ("white rice", "0.5", "lb")]),
    ("Spaghetti marinara", "italian", "savory", "saucy", None,
     [("spaghetti", "12", "oz"), ("marinara sauce", "24", "oz")]),
    ("Chicken parmesan", "italian", "savory", "crispy", "produces",
     [("chicken breast", "1.5", "lb"), ("marinara sauce", "12", "oz"), ("spaghetti", "8", "oz")]),
    ("Tomato beef pasta", "italian", "tangy", "tender", None,
     [("ground beef", "1", "lb"), ("spaghetti", "12", "oz"),
      ("canned diced tomato", "14.5", "oz")]),
    ("Egg fried rice", "chinese", "savory", "crispy", None,
     [("white rice", "1", "lb"), ("egg", "4", "each"), ("soy sauce", "2", "tbsp"),
      ("green onion", "1", "bunch")]),
    ("Tofu stir fry", "chinese", "umami", "tender", None,
     [("tofu", "28", "oz"), ("soy sauce", "3", "tbsp"), ("ginger", "0.1", "lb"),
      ("garlic", "3", "each")]),
    ("Beef and onions", "chinese", "savory", "saucy", None,
     [("ground beef", "1", "lb"), ("yellow onion", "1", "lb"), ("soy sauce", "2", "tbsp"),
      ("white rice", "0.5", "lb")]),
]  # fmt: skip


def _run(fn: Callable[[Maker, uuid.UUID, uuid.UUID], Awaitable[None]]) -> None:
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
                await s.execute(
                    text(
                        "update public.profiles set household_size = 2, zip = '10001', "
                        "weekly_budget_cents = 20000 where id = :u"
                    ),
                    {"u": users[0]},
                )
                await s.commit()
            await fn(maker, users[0], users[1])
        finally:
            async with maker() as s:
                await s.execute(
                    text("delete from meal_plans where user_id = any(:u)"), {"u": users}
                )
                await s.execute(text("delete from jobs where user_id = any(:u)"), {"u": users})
                await s.execute(text("delete from auth.users where id = any(:u)"), {"u": users})
                await s.commit()
            await engine.dispose()

    asyncio.run(wrapper())


async def _seed_library(maker: Maker, user: uuid.UUID, count: int = len(LIBRARY)) -> None:
    async with maker() as s:
        names = {name for row in LIBRARY for name, _, _ in row[5]}
        found = await s.execute(
            text("select name, id from public.ingredients where name = any(:n)"),
            {"n": sorted(names)},
        )
        ids = {name: iid for name, iid in found.all()}
        assert names <= ids.keys(), f"seed is missing {names - ids.keys()}"
        repo = SqlRecipeRepo(s)
        for title, cuisine, flavor, texture, role, items in LIBRARY[:count]:
            data = RecipeCreate(
                title=title,
                servings=4,
                cuisine=cuisine,
                flavor_tags=[flavor],
                texture_tags=[texture],
                cook_minutes=30,
                yields_leftovers=role == "produces",
                leftover_servings=2 if role == "produces" else None,
                leftover_base_tag="chicken" if role == "produces" else None,
                consumes_leftover_tag="chicken" if role == "consumes" else None,
                ingredients=[
                    IngredientIn(raw_text=f"{qty} {unit} {name}", qty=Decimal(qty), unit=unit)
                    for name, qty, unit in items
                ],
                steps=[StepIn(text="Cook it.")],
            )
            await repo.create(
                user,
                data,
                [
                    ResolvedIngredient(i, ids[n[0]])
                    for i, n in zip(data.ingredients, items, strict=True)
                ],
            )
        await s.commit()


def _client(maker: Maker, user: uuid.UUID) -> httpx.AsyncClient:
    app = create_app()

    async def session() -> Any:
        async with maker() as s:
            try:
                yield s
                await s.commit()
            except Exception:
                await s.rollback()
                raise

    app.dependency_overrides[get_session] = session
    app.dependency_overrides[current_user] = lambda: str(user)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _post(client: httpx.AsyncClient, week: date = WEEK, **body: Any) -> dict[str, Any]:
    r = await client.post("/v1/plans", json={"week_start": week.isoformat(), **body})
    assert r.status_code == 202, r.text
    out: dict[str, Any] = r.json()
    return out


async def _job(maker: Maker, job_id: str) -> Job:
    async with maker() as s:
        row = (
            await s.execute(
                text(
                    "select id, kind::text as kind, payload, user_id, attempts "
                    "from jobs where id = :i"
                ),
                {"i": uuid.UUID(job_id)},
            )
        ).one()
    payload = json.loads(row.payload) if isinstance(row.payload, str) else row.payload
    return Job(row.id, row.kind, payload, row.user_id, row.attempts)


async def _build(maker: Maker, client: httpx.AsyncClient, week: date = WEEK) -> dict[str, Any]:
    """POST /plans, run the queued job the way the worker would, return the plan."""
    accepted = await _post(client, week)
    job = await _job(maker, accepted["job_id"])
    assert job.kind == "generate_plan" and job.payload == {"plan_id": accepted["plan_id"]}
    await run_generate_plan(job, maker)
    r = await client.get(f"/v1/plans/{accepted['plan_id']}")
    assert r.status_code == 200, r.text
    plan: dict[str, Any] = r.json()
    plan["job_id_accepted"] = accepted["job_id"]
    return plan


def test_profile_to_ready_plan_with_a_failed_llm() -> None:
    async def body(maker: Maker, me: uuid.UUID, _other: uuid.UUID) -> None:
        await _seed_library(maker, me)
        async with _client(maker, me) as client:
            accepted = await _post(client)
            generating = (await client.get(f"/v1/plans/{accepted['plan_id']}")).json()
            assert generating["status"] == "generating" and generating["meals"] == []

            await run_generate_plan(await _job(maker, accepted["job_id"]), maker)
            plan = (await client.get(f"/v1/plans/{accepted['plan_id']}")).json()

        assert plan["status"] == "ready", plan
        assert plan["budget_cents"] == 20000 and plan["week_start"] == WEEK.isoformat()
        assert 0 < plan["total_est_cents"] <= 20000
        assert plan["solver"] in ("cpsat", "greedy")
        assert plan["notes_source"] == "template"  # fixture mode has no plan_notes fixture
        assert plan["explanation"] and plan["error"] is None
        meals = plan["meals"]
        assert [m["day"] for m in meals] == list(range(7))
        assert len({m["recipe_id"] for m in meals}) == 7
        assert all(m["title"] and m["slot"] == "dinner" and m["servings"] for m in meals)
        assert all(m["est_cost_cents"] is not None and m["locked"] is False for m in meals)
        by_id = {m["id"]: m for m in meals}
        for meal in meals:
            if meal["is_leftover_of"] is not None:
                source = by_id[meal["is_leftover_of"]]
                assert meal["leftover_from_day"] == source["day"] == meal["day"] - 1
                assert meal["transformation_note"]
            else:
                assert meal["leftover_from_day"] is None
        async with maker() as s:
            used = await s.scalar(
                text("select plan_generations from usage_counters where user_id = :u"), {"u": me}
            )
            linked = await s.scalar(
                text("select job_id from meal_plans where id = :p"),
                {"p": uuid.UUID(accepted["plan_id"])},
            )
        assert used == 1 and str(linked) == accepted["job_id"]

    _run(body)


def test_a_second_ready_plan_for_the_week_archives_the_first() -> None:
    async def body(maker: Maker, me: uuid.UUID, _other: uuid.UUID) -> None:
        await _seed_library(maker, me)
        async with _client(maker, me) as client:
            first = await _build(maker, client)
            second = await _build(maker, client)
            assert first["status"] == "ready" and second["status"] == "ready"
            assert first["id"] != second["id"]
            archived = (await client.get(f"/v1/plans/{first['id']}")).json()
            assert archived["status"] == "archived"
            listed = (await client.get("/v1/plans", params={"week_start": WEEK.isoformat()})).json()
            assert [p["id"] for p in listed] == [second["id"]]

    _run(body)


def test_too_few_recipes_is_an_infeasible_plan_not_a_failure() -> None:
    async def body(maker: Maker, me: uuid.UUID, _other: uuid.UUID) -> None:
        await _seed_library(maker, me, count=3)
        async with _client(maker, me) as client:
            plan = await _build(maker, client)
        assert plan["status"] == "infeasible", plan
        assert plan["infeasible_reason"] == "too_few_recipes"
        assert plan["meals"] == [] and plan["total_est_cents"] is None
        assert "3 recipes" in plan["explanation"]
        assert plan["error"] is None

    _run(body)


def test_a_plan_is_private_to_its_owner() -> None:
    async def body(maker: Maker, me: uuid.UUID, other: uuid.UUID) -> None:
        await _seed_library(maker, me)
        async with _client(maker, me) as mine:
            plan = await _build(maker, mine)
        async with _client(maker, other) as theirs:
            assert (await theirs.get(f"/v1/plans/{plan['id']}")).status_code == 404
            assert (await theirs.get("/v1/plans")).json() == []
        # The job also refuses to build someone else's plan.
        async with _client(maker, me) as mine:
            accepted = await _post(mine, WEEK + timedelta(weeks=1))
        job = await _job(maker, accepted["job_id"])
        stolen = Job(job.id, job.kind, job.payload, other, job.attempts)
        with pytest.raises(Exception, match="plan not found"):
            await run_generate_plan(stolen, maker)

    _run(body)


def test_in_flight_plan_is_returned_and_a_dead_job_reads_as_failed() -> None:
    async def body(maker: Maker, me: uuid.UUID, _other: uuid.UUID) -> None:
        async with _client(maker, me) as client:
            first = await _post(client)
            again = await _post(client)
            assert again == first
            async with maker() as s:
                used = await s.scalar(
                    text("select plan_generations from usage_counters where user_id = :u"),
                    {"u": me},
                )
                await s.execute(
                    text("update jobs set status = 'failed', done = true where id = :j"),
                    {"j": uuid.UUID(first["job_id"])},
                )
                await s.commit()
            assert used == 1
            failed = (await client.get(f"/v1/plans/{first['plan_id']}")).json()
            assert failed["status"] == "failed" and failed["error_code"] == "PLAN_FAILED"
            fresh = await _post(client)
            assert fresh["plan_id"] != first["plan_id"]

    _run(body)


def test_daily_plan_counter_stops_at_the_limit_and_rolls_back_failures() -> None:
    async def body(maker: Maker, a: uuid.UUID, b: uuid.UUID) -> None:
        today = datetime.now(UTC).date()
        week = lambda n: WEEK + timedelta(weeks=n)  # noqa: E731
        async with maker() as s:
            repo = SqlPlanRepo(s)
            first = await repo.start_generating(a, week(0), 9000, today, 2)
            second = await repo.start_generating(a, week(1), 9000, today, 2)
            assert first and first.created and second and second.created
            assert await repo.start_generating(a, week(2), 9000, today, 2) is None
            # Another user has their own count; the same week in flight is no new use.
            assert await repo.start_generating(b, week(0), 9000, today, 2)
            again = await repo.start_generating(a, week(0), 1234, today, 2)
            assert again and not again.created and again.plan_id == first.plan_id
            count = text("select plan_generations from usage_counters where user_id = :u")
            assert await s.scalar(count, {"u": a}) == 2

            # A failure after the quota was taken rolls the quota back with it.
            await s.execute(text("delete from meal_plans where user_id = :u"), {"u": a})
            await s.execute(text("delete from jobs where user_id = :u"), {"u": a})
            await s.execute(
                text("update usage_counters set plan_generations = 1 where user_id = :u"),
                {"u": a},
            )
            await s.commit()
            with pytest.raises(Exception, match="week_start"):
                await repo.start_generating(a, None, 9000, today, 2)  # type: ignore[arg-type]
            assert await s.scalar(count, {"u": a}) == 1

    _run(body)


def test_concurrent_posts_for_one_week_start_one_job() -> None:
    async def body(maker: Maker, me: uuid.UUID, _other: uuid.UUID) -> None:
        async with _client(maker, me) as one, _client(maker, me) as two:
            results = await asyncio.gather(*[_post(c) for c in (one, two, one, two)])
        assert all(r == results[0] for r in results)
        async with maker() as s:
            plans = await s.scalar(
                text("select count(*) from meal_plans where user_id = :u"), {"u": me}
            )
            jobs = await s.scalar(
                text("select count(*) from jobs where user_id = :u and kind = 'generate_plan'"),
                {"u": me},
            )
            used = await s.scalar(
                text("select plan_generations from usage_counters where user_id = :u"), {"u": me}
            )
        assert (plans, jobs, used) == (1, 1, 1)

    _run(body)
