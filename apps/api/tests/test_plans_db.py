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


# --- plan edits (JYR-33): lock, alternatives, swap, regenerate ---

MEAL_ROWS = (
    "select id, day, recipe_id, locked, is_leftover_of, servings, est_cost_cents, "
    "transformation_note from plan_meals where plan_id = :p order by day"
)


async def _meals(maker: Maker, plan_id: str) -> list[Any]:
    async with maker() as s:
        return list((await s.execute(text(MEAL_ROWS), {"p": uuid.UUID(plan_id)})).all())


async def _plan_row(maker: Maker, plan_id: str) -> Any:
    async with maker() as s:
        return (
            await s.execute(
                text(
                    "select status::text as status, updated_at, total_est_cents, explanation, "
                    "notes_source, solver, relaxed_constraints, job_id, budget_cents "
                    "from meal_plans where id = :p"
                ),
                {"p": uuid.UUID(plan_id)},
            )
        ).one()


async def _usage(maker: Maker, user: uuid.UUID) -> int:
    async with maker() as s:
        used = await s.scalar(
            text("select plan_generations from usage_counters where user_id = :u"), {"u": user}
        )
    return int(used or 0)


def _assert_alternative_keeps_week_unique(
    plan: dict[str, Any], meal: dict[str, Any], alt: dict[str, Any]
) -> None:
    """An alternative may not duplicate a dinner that stays. The one recipe it may take is the
    one the swapped dinner's unlocked leftover dependent has now: that dinner is re-solved with
    the swap (the alternative reports it as `dependent`), so the week stays seven different
    recipes. Recipe ids are new on every run, so which plan comes out varies, and whether a
    producer's alternatives include its dependent's recipe varies with it."""
    dependent = alt["dependent"]
    freed_day = None if dependent is None else dependent["day"]
    stays = {m["recipe_id"] for m in plan["meals"] if m["day"] not in (meal["day"], freed_day)}
    assert alt["recipe_id"] not in stays, alt
    if dependent is not None:
        assert dependent["day"] == meal["day"] + 1
        assert dependent["recipe_id"] not in stays and dependent["recipe_id"] != alt["recipe_id"]


async def _a_swappable_meal(client: httpx.AsyncClient, plan: dict[str, Any]) -> tuple[Any, Any]:
    """A meal that has alternatives, and those alternatives (every library recipe has a price)."""
    for meal in plan["meals"]:
        r = await client.get(f"/v1/plans/{plan['id']}/meals/{meal['id']}/alternatives")
        assert r.status_code == 200, r.text
        if r.json()["alternatives"]:
            return meal, r.json()
    raise AssertionError("no dinner of the plan has an alternative")


def test_lock_alternatives_and_swap_end_to_end() -> None:
    async def body(maker: Maker, me: uuid.UUID, _other: uuid.UUID) -> None:
        await _seed_library(maker, me)
        async with _client(maker, me) as client:
            plan = await _build(maker, client)
            assert plan["status"] == "ready", plan
            used_before = await _usage(maker, me)
            stamp = (await _plan_row(maker, plan["id"])).updated_at.isoformat()

            meal, found = await _a_swappable_meal(client, plan)
            alternatives = found["alternatives"]
            assert 1 <= len(alternatives) <= 3
            assert found["plan_updated_at"] == plan["updated_at"]
            for alt in alternatives:
                _assert_alternative_keeps_week_unique(plan, meal, alt)
            assert all(a["total_est_cents"] <= plan["budget_cents"] for a in alternatives)
            # Asking is free and changes nothing.
            assert (await _plan_row(maker, plan["id"])).updated_at.isoformat() == stamp
            assert await _usage(maker, me) == used_before

            # Lock another dinner, then swap this one for the first alternative.
            # An unrelated dinner: locking the swapped meal's leftover link would (rightly) make
            # the swap depend on the new recipe feeding it, which the alternatives don't promise.
            other = next(
                m
                for m in plan["meals"]
                if m["id"] != meal["id"]
                and m["leftover_from_day"] != meal["day"]
                and meal["leftover_from_day"] != m["day"]
            )
            locked = await client.patch(
                f"/v1/plans/{plan['id']}/meals/{other['id']}", json={"locked": True}
            )
            assert locked.status_code == 200, locked.text
            assert [m["locked"] for m in locked.json()["meals"]].count(True) == 1
            before_rows = await _meals(maker, plan["id"])

            chosen = alternatives[0]
            r = await client.post(
                f"/v1/plans/{plan['id']}/meals/{meal['id']}/swap",
                json={
                    "recipe_id": chosen["recipe_id"],
                    "expected_updated_at": locked.json()["updated_at"],
                },
            )
            assert r.status_code == 200, r.text
            swapped = r.json()
            after = {m["day"]: m for m in swapped["meals"]}
            assert after[meal["day"]]["recipe_id"] == chosen["recipe_id"]
            assert after[other["day"]]["locked"] is True
            assert after[other["day"]]["recipe_id"] == other["recipe_id"]
            assert swapped["updated_at"] != locked.json()["updated_at"]
            assert swapped["notes_source"] == "template" and swapped["explanation"]
            assert swapped["total_est_cents"] <= swapped["budget_cents"]
            costs = sum(m["est_cost_cents"] for m in swapped["meals"])
            assert costs == swapped["total_est_cents"] - 300  # the staples allowance
            assert len({m["recipe_id"] for m in swapped["meals"]}) == 7

        after_rows = await _meals(maker, plan["id"])
        assert [r.id for r in after_rows] == [r.id for r in before_rows]  # rows keep their ids
        assert [r.locked for r in after_rows] == [r.locked for r in before_rows]
        assert await _usage(maker, me) == used_before  # edits do not use a plan generation
        row = await _plan_row(maker, plan["id"])
        assert row.status == "ready" and row.job_id is None

    _run(body)


def test_every_alternative_keeps_the_week_unique_and_can_be_swapped_in() -> None:
    """Over every dinner of a plan, not just the first with an alternative: no alternative
    repeats a dinner that stays (a leftover dependent that is re-solved with the swap may hand
    over its recipe), and swapping such an alternative in leaves seven different recipes within
    budget, keeps a locked dinner, and uses no plan generation."""

    async def body(maker: Maker, me: uuid.UUID, _other: uuid.UUID) -> None:
        await _seed_library(maker, me)
        async with _client(maker, me) as client:
            plan = await _build(maker, client)
            assert plan["status"] == "ready", plan
            used_before = await _usage(maker, me)
            week_recipes = {m["recipe_id"] for m in plan["meals"]}
            listed = 0
            exchanges = []
            for meal in plan["meals"]:
                r = await client.get(f"/v1/plans/{plan['id']}/meals/{meal['id']}/alternatives")
                assert r.status_code == 200, r.text
                alternatives = r.json()["alternatives"]
                assert len(alternatives) <= 3
                assert len({a["recipe_id"] for a in alternatives}) == len(alternatives)
                for alt in alternatives:
                    listed += 1
                    _assert_alternative_keeps_week_unique(plan, meal, alt)
                    assert alt["recipe_id"] != meal["recipe_id"]
                    assert alt["total_est_cents"] <= plan["budget_cents"]
                    if alt["recipe_id"] in week_recipes:
                        exchanges.append((meal, alt))
            assert listed, "no dinner of the plan has an alternative"
            assert await _usage(maker, me) == used_before

            # An alternative that takes the recipe of the leftover dependent (when this plan
            # has one) can be swapped in: the dependent gives that recipe up.
            for meal, alt in exchanges[:1]:
                other = next(
                    (
                        m
                        for m in plan["meals"]
                        if m["day"] not in (meal["day"], alt["dependent"]["day"])
                        and m["leftover_from_day"] is None
                        and not any(x["leftover_from_day"] == m["day"] for x in plan["meals"])
                    ),
                    None,
                )  # an unrelated dinner to lock; without one the swap runs unlocked
                version = plan["updated_at"]
                if other is not None:
                    locked = await client.patch(
                        f"/v1/plans/{plan['id']}/meals/{other['id']}", json={"locked": True}
                    )
                    assert locked.status_code == 200, locked.text
                    version = locked.json()["updated_at"]
                r = await client.post(
                    f"/v1/plans/{plan['id']}/meals/{meal['id']}/swap",
                    json={"recipe_id": alt["recipe_id"], "expected_updated_at": version},
                )
                assert r.status_code == 200, r.text
                swapped = r.json()
                after = {m["day"]: m for m in swapped["meals"]}
                assert after[meal["day"]]["recipe_id"] == alt["recipe_id"]
                assert after[alt["dependent"]["day"]]["recipe_id"] != alt["recipe_id"]
                if other is not None:
                    assert after[other["day"]]["recipe_id"] == other["recipe_id"]
                    assert after[other["day"]]["locked"] is True
                assert len({m["recipe_id"] for m in swapped["meals"]}) == 7
                assert swapped["total_est_cents"] <= swapped["budget_cents"]
        assert await _usage(maker, me) == used_before

    _run(body)


def test_a_locked_dinner_survives_and_cannot_be_swapped() -> None:
    async def body(maker: Maker, me: uuid.UUID, _other: uuid.UUID) -> None:
        await _seed_library(maker, me)
        async with _client(maker, me) as client:
            plan = await _build(maker, client)
            meal = plan["meals"][2]
            base = f"/v1/plans/{plan['id']}/meals/{meal['id']}"
            assert (await client.patch(base, json={"locked": True})).status_code == 200
            alts = await client.get(f"{base}/alternatives")
            assert alts.status_code == 409 and alts.json()["error"]["code"] == "meal_locked"
            other = next(m["recipe_id"] for m in plan["meals"] if m["id"] != meal["id"])
            swap = await client.post(f"{base}/swap", json={"recipe_id": other})
            assert swap.status_code == 409 and swap.json()["error"]["code"] == "meal_locked"
            unlocked = await client.patch(base, json={"locked": False})
            assert not any(m["locked"] for m in unlocked.json()["meals"])

    _run(body)


def test_edits_are_private_to_the_plans_owner() -> None:
    async def body(maker: Maker, me: uuid.UUID, other: uuid.UUID) -> None:
        await _seed_library(maker, me)
        async with _client(maker, me) as mine:
            plan = await _build(maker, mine)
        before = (await _meals(maker, plan["id"]), await _plan_row(maker, plan["id"]))
        meal = plan["meals"][3]["id"]
        base = f"/v1/plans/{plan['id']}"
        async with _client(maker, other) as theirs:
            seen = [
                await theirs.patch(f"{base}/meals/{meal}", json={"locked": True}),
                await theirs.get(f"{base}/meals/{meal}/alternatives"),
                await theirs.post(
                    f"{base}/meals/{meal}/swap", json={"recipe_id": plan["meals"][4]["recipe_id"]}
                ),
                await theirs.post(f"{base}/regenerate"),
            ]
        assert [r.status_code for r in seen] == [404] * 4, [r.text for r in seen]
        after = (await _meals(maker, plan["id"]), await _plan_row(maker, plan["id"]))
        assert before == after
        assert await _usage(maker, other) == 0
        async with maker() as s:
            queued = await s.scalar(
                text("select count(*) from jobs where user_id = any(:u)"), {"u": [me, other]}
            )
        assert queued == 1  # only the original generation job

    _run(body)


def test_a_swap_with_an_old_version_conflicts_and_changes_nothing() -> None:
    async def body(maker: Maker, me: uuid.UUID, _other: uuid.UUID) -> None:
        await _seed_library(maker, me)
        async with _client(maker, me) as client:
            plan = await _build(maker, client)
            meal, found = await _a_swappable_meal(client, plan)
            other = next(m for m in plan["meals"] if m["id"] != meal["id"])
            await client.patch(f"/v1/plans/{plan['id']}/meals/{other['id']}", json={"locked": True})
            before = await _meals(maker, plan["id"])
            r = await client.post(
                f"/v1/plans/{plan['id']}/meals/{meal['id']}/swap",
                json={
                    "recipe_id": found["alternatives"][0]["recipe_id"],
                    "expected_updated_at": found["plan_updated_at"],  # read before the lock
                },
            )
            assert r.status_code == 409 and r.json()["error"]["code"] == "plan_stale"
            assert await _meals(maker, plan["id"]) == before

    _run(body)


async def _racing_swap(
    maker: Maker,
    client: httpx.AsyncClient,
    plan: dict[str, Any],
    meal: dict[str, Any],
    recipe_id: str,
    race: Callable[[AsyncSession], Awaitable[None]],
) -> httpx.Response:
    """POST a swap; after it has read and solved, and just before it writes, `race` commits
    some other change from a different session."""
    from mise.db.pantry import SqlPantryRepo
    from mise.db.planner_pool import SqlPoolRepo
    from mise.db.prices import SqlPriceRepo
    from mise.db.profiles import SqlProfileRepo
    from mise.planner.edit_service import EditDeps, PlanEditService
    from mise.pricing.provider import NoProvider
    from mise.pricing.service import PriceService
    from mise.routers.plans import get_edit_service

    class Racing(SqlPlanRepo):
        async def replace_week(self, *args: Any, **kwargs: Any) -> None:
            async with maker() as other_session:
                await race(other_session)
                await other_session.commit()
            await super().replace_week(*args, **kwargs)

    async def racing_service() -> Any:
        async with maker() as s:
            prices = SqlPriceRepo(s)
            yield PlanEditService(
                EditDeps(
                    plans=Racing(s),
                    profiles=SqlProfileRepo(s),
                    pool=SqlPoolRepo(s),
                    recipes=SqlRecipeRepo(s),
                    pantry=SqlPantryRepo(s),
                    prices=prices,
                    quoter=PriceService(prices, NoProvider()),
                )
            )

    app = client._transport.app  # type: ignore[attr-defined]
    app.dependency_overrides[get_edit_service] = racing_service
    return await client.post(
        f"/v1/plans/{plan['id']}/meals/{meal['id']}/swap", json={"recipe_id": recipe_id}
    )


def test_a_swap_that_races_another_change_fails_without_writing() -> None:
    async def body(maker: Maker, me: uuid.UUID, _other: uuid.UUID) -> None:
        await _seed_library(maker, me)
        async with _client(maker, me) as client:
            plan = await _build(maker, client)
            meal, found = await _a_swappable_meal(client, plan)
            chosen = found["alternatives"][0]["recipe_id"]
            # A dinner unrelated to the swapped one. The lock `another_tab` lands stays for the
            # races after it, and a locked dinner that reuses the swapped dinner's leftovers
            # makes the swap refuse (`locked_dependent`) before it can go stale. Which dinners
            # are linked varies with the plan, which varies per run (recipe ids are random).
            victim = next(
                m
                for m in plan["meals"]
                if m["id"] != meal["id"]
                and m["leftover_from_day"] != meal["day"]
                and meal["leftover_from_day"] != m["day"]
            )
            plan_id = uuid.UUID(plan["id"])
            before = {r.day: r.recipe_id for r in await _meals(maker, plan["id"])}

            async def another_tab(s: AsyncSession) -> None:  # a lock lands from another tab
                await SqlPlanRepo(s).set_locked(me, plan_id, uuid.UUID(victim["id"]), True, None)

            async def recipe_edit(s: AsyncSession) -> None:  # the chosen recipe is edited
                await s.execute(
                    text("update recipes set updated_at = clock_timestamp() where id = :r"),
                    {"r": uuid.UUID(chosen)},
                )

            async def profile_edit(s: AsyncSession) -> None:  # the profile changes (an allergy)
                await s.execute(
                    text("update profiles set updated_at = clock_timestamp() where id = :u"),
                    {"u": me},
                )

            async def deleted_link(s: AsyncSession) -> None:  # a meal row moves under the swap
                await s.execute(
                    text("update plan_meals set recipe_id = :r where id = :m"),
                    {"r": uuid.UUID(chosen), "m": uuid.UUID(victim["id"])},
                )

            for race in (another_tab, recipe_edit, profile_edit, deleted_link):
                r = await _racing_swap(maker, client, plan, meal, chosen, race)
                assert r.status_code == 409, (race.__name__, r.text)
                assert r.json()["error"]["code"] == "plan_stale", race.__name__
                after = {x.day: x.recipe_id for x in await _meals(maker, plan["id"])}
                # Nothing of the swap landed; only the other change did.
                assert str(after[meal["day"]]) == meal["recipe_id"], race.__name__
                if race is not deleted_link:
                    assert after == before, race.__name__
                else:
                    await _restore(maker, victim["id"], victim["recipe_id"])

    _run(body)


async def _restore(maker: Maker, meal_id: str, recipe_id: str) -> None:
    async with maker() as s:
        await s.execute(
            text("update plan_meals set recipe_id = :r where id = :m"),
            {"r": uuid.UUID(recipe_id), "m": uuid.UUID(meal_id)},
        )
        await s.commit()


def test_a_failed_write_rolls_the_whole_swap_back(monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(maker: Maker, me: uuid.UUID, _other: uuid.UUID) -> None:
        await _seed_library(maker, me)
        async with _client(maker, me) as client:
            plan = await _build(maker, client)
            meal, found = await _a_swappable_meal(client, plan)
            before = (await _meals(maker, plan["id"]), await _plan_row(maker, plan["id"]))

            real = SqlPlanRepo._write_week

            async def half_written(self: SqlPlanRepo, *args: Any, **kwargs: Any) -> None:
                await real(self, *args, **kwargs)
                raise RuntimeError("connection dropped after the writes")

            monkeypatch.setattr(SqlPlanRepo, "_write_week", half_written)
            with pytest.raises(RuntimeError, match="dropped"):  # the test client re-raises
                await client.post(
                    f"/v1/plans/{plan['id']}/meals/{meal['id']}/swap",
                    json={"recipe_id": found["alternatives"][0]["recipe_id"]},
                )
            after = (await _meals(maker, plan["id"]), await _plan_row(maker, plan["id"]))
            assert before == after

    _run(body)


def test_regeneration_replaces_the_week_in_place_keeping_locks() -> None:
    async def body(maker: Maker, me: uuid.UUID, _other: uuid.UUID) -> None:
        await _seed_library(maker, me)
        async with _client(maker, me) as client:
            plan = await _build(maker, client)
            keep = plan["meals"][1]
            await client.patch(f"/v1/plans/{plan['id']}/meals/{keep['id']}", json={"locked": True})
            before = await _meals(maker, plan["id"])
            assert await _usage(maker, me) == 1

            r = await client.post(f"/v1/plans/{plan['id']}/regenerate")
            assert r.status_code == 202, r.text
            accepted = r.json()
            assert accepted["plan_id"] == plan["id"] and accepted["status"] == "regenerating"
            assert await _usage(maker, me) == 2  # a regeneration is a plan generation
            # Asking again joins the job in flight and costs nothing.
            again = await client.post(f"/v1/plans/{plan['id']}/regenerate")
            assert again.json() == accepted and await _usage(maker, me) == 2

            mid = (await client.get(f"/v1/plans/{plan['id']}")).json()
            assert mid["status"] == "ready" and mid["regeneration"]["status"] == "running"
            assert [m["recipe_id"] for m in mid["meals"]] == [m["recipe_id"] for m in plan["meals"]]
            blocked = await client.patch(
                f"/v1/plans/{plan['id']}/meals/{keep['id']}", json={"locked": False}
            )
            assert (
                blocked.status_code == 409
                and blocked.json()["error"]["code"] == "plan_regenerating"
            )

            job = await _job(maker, accepted["job_id"])
            assert job.kind == "generate_plan" and job.payload["mode"] == "regenerate"
            assert job.payload["plan_id"] == plan["id"]
            result = await run_generate_plan(job, maker)
            async with maker() as s:  # what the worker does when the handler returns
                await s.execute(
                    text(
                        "update jobs set status = 'succeeded', done = true, "
                        "result = cast(:r as jsonb) where id = :j"
                    ),
                    {"r": json.dumps(result), "j": job.id},
                )
                await s.commit()
            assert result["outcome"] == "applied"

            done = (await client.get(f"/v1/plans/{plan['id']}")).json()
            assert done["status"] == "ready" and done["id"] == plan["id"]
            assert done["regeneration"]["status"] == "applied"
            meals = {m["day"]: m for m in done["meals"]}
            assert meals[keep["day"]]["recipe_id"] == keep["recipe_id"]
            assert meals[keep["day"]]["locked"] is True
            assert len({m["recipe_id"] for m in done["meals"]}) == 7
            assert done["total_est_cents"] <= done["budget_cents"]
            assert done["updated_at"] != plan["updated_at"]
        after = await _meals(maker, plan["id"])
        assert [r.id for r in after] == [r.id for r in before]  # the same rows, in place
        async with maker() as s:
            plans = await s.scalar(
                text("select count(*) from meal_plans where user_id = :u"), {"u": me}
            )
        assert plans == 1  # no second plan row, nothing archived

    _run(body)


def test_a_failed_regeneration_keeps_the_current_plan() -> None:
    async def body(maker: Maker, me: uuid.UUID, _other: uuid.UUID) -> None:
        await _seed_library(maker, me)
        async with _client(maker, me) as client:
            plan = await _build(maker, client)
            before = (await _meals(maker, plan["id"]), await _plan_row(maker, plan["id"]))
            # The budget no longer covers any week: the job finds nothing and changes nothing.
            async with maker() as s:
                await s.execute(
                    text("update meal_plans set budget_cents = 300 where id = :p"),
                    {"p": uuid.UUID(plan["id"])},
                )
                await s.execute(
                    text("update meal_plans set updated_at = :t where id = :p"),
                    {"t": before[1].updated_at, "p": uuid.UUID(plan["id"])},
                )
                await s.commit()
            accepted = (await client.post(f"/v1/plans/{plan['id']}/regenerate")).json()
            result = await run_generate_plan(await _job(maker, accepted["job_id"]), maker)
            assert result["outcome"] == "infeasible"
            async with maker() as s:
                await s.execute(
                    text(
                        "update jobs set status = 'succeeded', done = true, "
                        "result = cast(:r as jsonb) where id = :j"
                    ),
                    {"r": json.dumps(result), "j": uuid.UUID(accepted["job_id"])},
                )
                await s.commit()
            kept = (await client.get(f"/v1/plans/{plan['id']}")).json()
            assert kept["status"] == "ready" and kept["error"] is None
            assert kept["regeneration"]["status"] == "infeasible"
            assert "unchanged" in kept["regeneration"]["message"]
            assert [m["recipe_id"] for m in kept["meals"]] == [
                m["recipe_id"] for m in plan["meals"]
            ]
            assert kept["explanation"] == plan["explanation"]
            assert await _meals(maker, plan["id"]) == before[0]

    _run(body)


def test_a_crashed_regeneration_job_leaves_the_plan_readable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def body(maker: Maker, me: uuid.UUID, _other: uuid.UUID) -> None:
        await _seed_library(maker, me)
        async with _client(maker, me) as client:
            plan = await _build(maker, client)
            before = await _meals(maker, plan["id"])
            accepted = (await client.post(f"/v1/plans/{plan['id']}/regenerate")).json()

            real = SqlPlanRepo._write_week

            async def half_written(self: SqlPlanRepo, *args: Any, **kwargs: Any) -> None:
                await real(self, *args, **kwargs)
                raise RuntimeError("connection dropped after the writes")

            monkeypatch.setattr(SqlPlanRepo, "_write_week", half_written)
            with pytest.raises(RuntimeError, match="dropped"):
                await run_generate_plan(await _job(maker, accepted["job_id"]), maker)
            assert await _meals(maker, plan["id"]) == before  # the half write rolled back
            async with maker() as s:  # the worker marks the job failed
                await s.execute(
                    text("update jobs set status = 'failed', done = true where id = :j"),
                    {"j": uuid.UUID(accepted["job_id"])},
                )
                await s.commit()
            shown = (await client.get(f"/v1/plans/{plan['id']}")).json()
            assert shown["status"] == "ready" and shown["error"] is None
            assert shown["regeneration"]["status"] == "failed"
            assert len(shown["meals"]) == 7

    _run(body)


def test_a_regeneration_for_a_plan_edited_since_is_discarded() -> None:
    async def body(maker: Maker, me: uuid.UUID, _other: uuid.UUID) -> None:
        await _seed_library(maker, me)
        async with _client(maker, me) as client:
            plan = await _build(maker, client)
            accepted = (await client.post(f"/v1/plans/{plan['id']}/regenerate")).json()
            before = await _meals(maker, plan["id"])
            async with maker() as s:  # something moved the plan's version after it was queued
                await s.execute(
                    text("update meal_plans set updated_at = clock_timestamp() where id = :p"),
                    {"p": uuid.UUID(plan["id"])},
                )
                await s.commit()
            result = await run_generate_plan(await _job(maker, accepted["job_id"]), maker)
            assert result["outcome"] == "stale"
            assert await _meals(maker, plan["id"]) == before

    _run(body)


def test_a_regeneration_never_drops_a_lock_the_profile_now_forbids() -> None:
    async def body(maker: Maker, me: uuid.UUID, _other: uuid.UUID) -> None:
        await _seed_library(maker, me)
        async with _client(maker, me) as client:
            plan = await _build(maker, client)
            async with maker() as s:  # find a dinner with an allergen and lock it
                rows = (
                    await s.execute(
                        text(
                            "select m.id, m.day, a from plan_meals m "
                            "join recipe_ingredients ri on ri.recipe_id = m.recipe_id "
                            "join ingredients i on i.id = ri.ingredient_id, "
                            "unnest(i.allergens) a where m.plan_id = :p order by m.day"
                        ),
                        {"p": uuid.UUID(plan["id"])},
                    )
                ).all()
            assert rows, "the seeded library should have an allergen on the plan"
            meal_id, day, allergen = rows[0]
            await client.patch(f"/v1/plans/{plan['id']}/meals/{meal_id}", json={"locked": True})
            async with maker() as s:  # the user then adds that allergy
                await s.execute(
                    text("update profiles set allergies = array[cast(:a as text)] where id = :u"),
                    {"a": allergen, "u": me},
                )
                await s.commit()
            before = (await _meals(maker, plan["id"]), await _usage(maker, me))
            r = await client.post(f"/v1/plans/{plan['id']}/regenerate")
            assert r.status_code == 409, r.text
            assert r.json()["error"]["code"] == "locked_meal_ineligible"
            assert (await _meals(maker, plan["id"]), await _usage(maker, me)) == before
            async with maker() as s:
                jobs = await s.scalar(
                    text("select count(*) from jobs where user_id = :u"), {"u": me}
                )
            assert jobs == 1  # no regeneration was queued, and the lock is still set
            assert day is not None

    _run(body)


def test_regeneration_requests_stop_at_the_daily_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr(
        "mise.routers.plans.get_settings", lambda: SimpleNamespace(PLAN_GENERATIONS_PER_DAY=2)
    )

    async def body(maker: Maker, me: uuid.UUID, _other: uuid.UUID) -> None:
        await _seed_library(maker, me)
        async with _client(maker, me) as client:
            plan = await _build(maker, client)  # generation 1 of 2
            first = await client.post(f"/v1/plans/{plan['id']}/regenerate")  # generation 2 of 2
            assert first.status_code == 202
            async with maker() as s:  # the job ends
                await s.execute(
                    text("update jobs set status = 'succeeded', done = true where id = :j"),
                    {"j": uuid.UUID(first.json()["job_id"])},
                )
                await s.commit()
            blocked = await client.post(f"/v1/plans/{plan['id']}/regenerate")
            assert blocked.status_code == 429 and blocked.json()["error"]["code"] == "rate_limited"
            assert await _usage(maker, me) == 2
            fresh = await client.post(
                "/v1/plans", json={"week_start": (WEEK + timedelta(weeks=1)).isoformat()}
            )
            assert fresh.status_code == 429  # generation and regeneration share the one limit

    _run(body)


def test_concurrent_regenerations_start_one_job_and_one_use() -> None:
    async def body(maker: Maker, me: uuid.UUID, _other: uuid.UUID) -> None:
        await _seed_library(maker, me)
        async with _client(maker, me) as one, _client(maker, me) as two:
            plan = await _build(maker, one)
            url = f"/v1/plans/{plan['id']}/regenerate"
            replies = await asyncio.gather(*[c.post(url) for c in (one, two, one, two)])
        assert {r.status_code for r in replies} == {202}
        assert len({r.json()["job_id"] for r in replies}) == 1
        async with maker() as s:
            jobs = await s.scalar(
                text(
                    "select count(*) from jobs "
                    "where user_id = :u and payload ->> 'mode' = 'regenerate'"
                ),
                {"u": me},
            )
        assert jobs == 1 and await _usage(maker, me) == 2

    _run(body)


def _link_invariants(meals: list[dict[str, Any]]) -> None:
    by_id = {m["id"]: m for m in meals}
    for meal in meals:
        if meal["is_leftover_of"] is None:
            assert meal["leftover_from_day"] is None and meal["transformation_note"] is None
        else:
            producer = by_id[meal["is_leftover_of"]]
            assert producer["day"] == meal["day"] - 1 == meal["leftover_from_day"]
            assert producer["servings"] > meal["servings"]  # it cooked the extra portion
            assert meal["transformation_note"]


def test_swapping_a_producer_resolves_the_dinner_that_used_its_leftovers() -> None:
    async def body(maker: Maker, me: uuid.UUID, _other: uuid.UUID) -> None:
        await _seed_library(maker, me)
        async with _client(maker, me) as client:
            plan = await _build(maker, client)
            consumer = next((m for m in plan["meals"] if m["is_leftover_of"]), None)
            assert consumer is not None, "the seeded library pairs a producer with a consumer"
            _link_invariants(plan["meals"])
            producer = next(m for m in plan["meals"] if m["id"] == consumer["is_leftover_of"])
            base = f"/v1/plans/{plan['id']}/meals/{producer['id']}"
            found = (await client.get(f"{base}/alternatives")).json()
            assert found["alternatives"]
            assert all(a["dependent"]["day"] == consumer["day"] for a in found["alternatives"])
            chosen = found["alternatives"][0]
            reply = await client.post(f"{base}/swap", json={"recipe_id": chosen["recipe_id"]})
            assert reply.status_code == 200, (chosen["title"], reply.text)
            swapped = reply.json()
            _link_invariants(swapped["meals"])
            after = {m["day"]: m for m in swapped["meals"]}
            assert after[producer["day"]]["recipe_id"] == chosen["recipe_id"]
            assert after[consumer["day"]]["recipe_id"] == chosen["dependent"]["recipe_id"]
            if after[consumer["day"]]["is_leftover_of"] is None:
                assert after[producer["day"]]["servings"] == 2  # no extra portion any more
            # Every other dinner is the one it was.
            untouched = {producer["day"], consumer["day"]}
            for meal in plan["meals"]:
                if meal["day"] not in untouched:
                    assert after[meal["day"]]["recipe_id"] == meal["recipe_id"]
            assert len({m["recipe_id"] for m in swapped["meals"]}) == 7

            # With the dependent locked, only a producer of the same leftovers may replace it.
            again = await client.patch(
                f"/v1/plans/{plan['id']}/meals/{after[consumer['day']]['id']}",
                json={"locked": True},
            )
            assert again.status_code == 200

    _run(body)
