"""Real-Postgres tests for the grocery list: the seeded catalog and prices, the pantry, the
recipes and plans tables, and the grocery tables themselves.

Skipped unless DATABASE_URL points at a database with supabase/migrations and supabase/seed.sql
applied. No model is involved: the price service has no provider.
"""

import asyncio
import os
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from mise.db.engine import to_async_url
from mise.db.grocery import SqlGroceryRepo
from mise.db.pantry import SqlPantryRepo
from mise.db.prices import SqlPriceRepo
from mise.db.profiles import SqlProfileRepo
from mise.db.recipes import ResolvedIngredient, SqlRecipeRepo
from mise.grocery.aisles import aisle_rank
from mise.grocery.service import GroceryError, GroceryService
from mise.pricing.packages import STAPLES_ALLOWANCE_CENTS
from mise.schemas.pantry import PantryItemIn
from mise.schemas.recipes import IngredientIn, RecipeCreate, StepIn

pytestmark = [
    pytest.mark.db,
    pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="DATABASE_URL not set"),
]

Maker = async_sessionmaker[AsyncSession]
WEEK = date(2026, 11, 30)
CHICKEN_PRICE = 1000  # a regional cache row, so it does not depend on the seed price
FAR_FUTURE = datetime(2099, 1, 1, tzinfo=UTC)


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
                    text("update public.profiles set zip = '10001' where id = :u"), {"u": users[0]}
                )
                await s.commit()
            await fn(maker, users[0], users[1])
        finally:
            async with maker() as s:
                # grocery lists, items and plan meals go with their plan; recipes with the user
                await s.execute(
                    text("delete from meal_plans where user_id = any(:u)"), {"u": users}
                )
                await s.execute(
                    text(
                        "delete from price_estimates where region = '100' and ingredient_id in "
                        "(select id from ingredients where name = 'chicken breast')"
                    )
                )
                await s.execute(text("delete from auth.users where id = any(:u)"), {"u": users})
                await s.commit()
            await engine.dispose()

    asyncio.run(wrapper())


async def _ingredient(s: AsyncSession, name: str) -> tuple[uuid.UUID, Decimal, str, int]:
    """id, package size, package unit and the seeded national package price."""
    row = (
        await s.execute(
            text(
                "select i.id, i.package_size, i.package_unit, p.package_price_cents "
                "from ingredients i join price_estimates p on p.ingredient_id = i.id "
                "and p.region = '000' where i.name = :n"
            ),
            {"n": name},
        )
    ).one()
    return row.id, row.package_size, row.package_unit, row.package_price_cents


async def _recipe(
    s: AsyncSession,
    user: uuid.UUID,
    title: str,
    lines: list[tuple[uuid.UUID, Decimal, str]],
) -> uuid.UUID:
    data = RecipeCreate(
        title=title,
        servings=4,
        ingredients=[
            IngredientIn(raw_text=f"{qty} {unit} item", qty=qty, unit=unit)
            for _, qty, unit in lines
        ],
        steps=[StepIn(text="Cook it.")],
    )
    recipe = await SqlRecipeRepo(s).create(
        user,
        data,
        [
            ResolvedIngredient(i, iid)
            for i, (iid, _, _) in zip(data.ingredients, lines, strict=True)
        ],
    )
    return recipe.id


async def _plan(
    s: AsyncSession, user: uuid.UUID, recipes: list[uuid.UUID], status: str = "ready"
) -> tuple[uuid.UUID, list[uuid.UUID]]:
    plan_id = (
        await s.execute(
            text(
                "insert into meal_plans (user_id, week_start, status, budget_cents) "
                "values (:u, :w, cast(:s as plan_status), 20000) returning id"
            ),
            {"u": user, "w": WEEK, "s": status},
        )
    ).scalar_one()
    meal_ids = []
    for day, recipe_id in enumerate(recipes):
        meal_ids.append(
            (
                await s.execute(
                    text(
                        "insert into plan_meals (plan_id, day, recipe_id, servings) "
                        "values (:p, :d, :r, 4) returning id"
                    ),
                    {"p": plan_id, "d": day, "r": recipe_id},
                )
            ).scalar_one()
        )
    return plan_id, meal_ids


def _service(s: AsyncSession) -> GroceryService:
    return GroceryService(
        SqlGroceryRepo(s),
        SqlRecipeRepo(s),
        SqlPantryRepo(s),
        SqlProfileRepo(s),
        SqlPriceRepo(s),
    )


def test_list_is_built_priced_from_the_cache_and_seed_and_rebuilt_in_place() -> None:
    async def body(maker: Maker, user: uuid.UUID, other: uuid.UUID) -> None:
        async with maker() as s:
            chicken, c_size, c_unit, _ = await _ingredient(s, "chicken breast")
            rice, r_size, r_unit, rice_price = await _ingredient(s, "white rice")
            # The regional cache (zip3 100) prices the chicken; the national seed prices the rice.
            await s.execute(
                text(
                    "insert into price_estimates (ingredient_id, region, unit, unit_price_cents, "
                    "package_price_cents, source, confidence, expires_at) "
                    "values (:i, '100', :u, 1, :p, 'llm', 0.4, :e)"
                ),
                {"i": chicken, "u": c_unit, "p": CHICKEN_PRICE, "e": FAR_FUTURE},
            )
            # Chicken: 1.5 + 1 packages of need is 2.5, so 3 packages. Rice: 2 packages of need
            # with 1 package in the pantry is 1 package.
            r1 = await _recipe(
                s, user, "A", [(chicken, c_size * Decimal("1.5"), c_unit), (rice, r_size, r_unit)]
            )
            r2 = await _recipe(s, user, "B", [(chicken, c_size, c_unit), (rice, r_size, r_unit)])
            plan_id, meal_ids = await _plan(s, user, [r1, r2])
            await SqlPantryRepo(s).create(
                user, PantryItemIn(ingredient_id=rice, quantity=r_size, unit=r_unit)
            )
            await s.commit()

        async with maker() as s:
            stored = await _service(s).rebuild(user, plan_id)
            await s.commit()
        by_name = {i.display_name: i for i in stored.items}
        c, r = by_name["chicken breast"], by_name["white rice"]
        assert (c.qty, c.unit, c.est_cost_cents) == (c_size * 3, c_unit, 3 * CHICKEN_PRICE)
        assert c.needed_qty == (c_size * Decimal("2.5")).quantize(Decimal("0.001"))
        assert (r.est_cost_cents, r.in_pantry) == (rice_price, False)
        assert r.qty == r_size
        assert c.used_by == tuple(meal_ids) and c.in_pantry is False and c.checked is False
        assert stored.total_est_cents == 3 * CHICKEN_PRICE + rice_price + STAPLES_ALLOWANCE_CENTS
        ranks = [aisle_rank(i.category) for i in stored.items]
        assert ranks == sorted(ranks)

        # Check the chicken off, take one dinner out of the week, rebuild.
        async with maker() as s:
            await s.execute(
                text("update grocery_items set checked = true where id = :i"), {"i": c.id}
            )
            await s.execute(text("delete from plan_meals where id = :m"), {"m": meal_ids[1]})
            await s.commit()
        async with maker() as s:
            again = await _service(s).rebuild(user, plan_id)
            await s.commit()
        by_name = {i.display_name: i for i in again.items}
        assert again.id == stored.id
        assert by_name["chicken breast"].id == c.id and by_name["chicken breast"].checked is True
        assert by_name["chicken breast"].est_cost_cents == 2 * CHICKEN_PRICE  # 1.5 packages
        assert by_name["chicken breast"].used_by == (meal_ids[0],)
        async with maker() as s:
            count = (
                await s.execute(
                    text("select count(*) from grocery_items where list_id = :l"), {"l": again.id}
                )
            ).scalar_one()
            assert count == len(again.items) == 2
            assert (await _service(s).get(user, plan_id)) == again
            # Nothing priced by a model: the price cache gained no row for the rice.
            extra = (
                await s.execute(
                    text(
                        "select count(*) from price_estimates where region = '100' "
                        "and ingredient_id = (select id from ingredients where name = 'white rice')"
                    )
                )
            ).scalar_one()
            assert extra == 0

    _run(body)


def test_other_users_and_unready_plans_are_refused() -> None:
    async def body(maker: Maker, user: uuid.UUID, other: uuid.UUID) -> None:
        async with maker() as s:
            rice, r_size, r_unit, _ = await _ingredient(s, "white rice")
            recipe = await _recipe(s, user, "A", [(rice, r_size, r_unit)])
            live, _ = await _plan(s, user, [recipe])
            await s.commit()
        async with maker() as s:
            with pytest.raises(GroceryError) as err:
                await _service(s).rebuild(other, live)
            assert err.value.code == GroceryError.NOT_FOUND
            await _service(s).rebuild(user, live)
            await s.commit()
        async with maker() as s:
            assert await _service(s).get(other, live) is None
            assert await _service(s).get(user, live) is not None
            await s.execute(
                text("update meal_plans set status = 'archived' where id = :p"), {"p": live}
            )
            await s.commit()
        async with maker() as s:
            with pytest.raises(GroceryError) as err:
                await _service(s).rebuild(user, live)
            assert err.value.code == GroceryError.NOT_READY
            # The list built while it was ready is still there.
            assert await _service(s).get(user, live) is not None

    _run(body)


def test_a_list_that_belongs_to_another_user_is_never_overwritten() -> None:
    async def body(maker: Maker, user: uuid.UUID, other: uuid.UUID) -> None:
        async with maker() as s:
            rice, r_size, r_unit, _ = await _ingredient(s, "white rice")
            recipe = await _recipe(s, user, "A", [(rice, r_size, r_unit)])
            plan_id, _ = await _plan(s, user, [recipe])
            await s.commit()
        async with maker() as s:
            built = await _service(s).rebuild(user, plan_id)
            await s.commit()
        async with maker() as s:
            from mise.grocery.builder import GroceryList

            empty = GroceryList((), 0, STAPLES_ALLOWANCE_CENTS, STAPLES_ALLOWANCE_CENTS, 0)
            with pytest.raises(LookupError):
                await SqlGroceryRepo(s).save_list(other, plan_id, empty)
            await s.rollback()
        async with maker() as s:
            assert await SqlGroceryRepo(s).get_list(user, plan_id) == built

    _run(body)
