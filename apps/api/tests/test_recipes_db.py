"""Real-Postgres tests for recipes and canonicalization. Skipped unless DATABASE_URL points at a
database with supabase/migrations and supabase/seed.sql applied."""

import asyncio
import os
import uuid
from collections.abc import Awaitable, Callable
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from mise.db.engine import to_async_url
from mise.db.ingredients import SqlIngredientMatcher
from mise.db.recipes import ResolvedIngredient, SqlRecipeRepo
from mise.recipes.canonicalize import Canonicalizer
from mise.schemas.recipes import IngredientIn, RecipeCreate, RecipePatch

pytestmark = [
    pytest.mark.db,
    pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="DATABASE_URL not set"),
]


def _run(fn: Callable[[AsyncSession, uuid.UUID, uuid.UUID], Awaitable[None]]) -> None:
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
            async with maker() as s:
                await fn(s, users[0], users[1])
        finally:
            async with maker() as s:
                await s.execute(text("delete from auth.users where id = any(:u)"), {"u": users})
                await s.commit()
            await engine.dispose()

    asyncio.run(wrapper())


def _create_body() -> RecipeCreate:
    return RecipeCreate(
        title="Db recipe",
        servings=4,
        ingredients=[
            IngredientIn(raw_text="yellow onion", qty=Decimal("2")),
            IngredientIn(raw_text="zzzz not a food qqqq", qty=Decimal("0.333")),
        ],
        steps=[{"text": "Cook"}],  # type: ignore[list-item]
    )


def test_canonicalizer_against_seed() -> None:
    async def body(s: AsyncSession, _a: uuid.UUID, _b: uuid.UUID) -> None:
        matches = await Canonicalizer(SqlIngredientMatcher(s)).canonicalize(
            ["Yellow Onion", "scallions", "zzzz not a food qqqq"]
        )
        assert matches[0].ingredient_id is not None and matches[0].method == "exact"
        assert matches[1].ingredient_id is not None  # alias of green onion
        assert matches[2].ingredient_id is None

    _run(body)


def test_repo_round_trip_and_ownership() -> None:
    async def body(s: AsyncSession, me: uuid.UUID, other: uuid.UUID) -> None:
        repo = SqlRecipeRepo(s)
        matcher = SqlIngredientMatcher(s)
        data = _create_body()
        matches = await Canonicalizer(matcher).canonicalize([i.raw_text for i in data.ingredients])
        resolved = [
            ResolvedIngredient(i, m.ingredient_id)
            for i, m in zip(data.ingredients, matches, strict=True)
        ]
        rec = await repo.create(me, data, resolved)
        assert rec.source_type == "manual"
        assert [i.match_status for i in rec.ingredients] == ["matched", "unmatched"]
        assert rec.ingredients[1].qty == Decimal("0.333")

        assert await repo.get(other, rec.id) is None
        assert await repo.update(other, rec.id, RecipePatch(title="x"), None) is None
        assert await repo.delete(other, rec.id) is False
        assert [r.id for r in await repo.list_page(other, limit=10)] == []
        assert [r.id for r in await repo.list_page(me, limit=10)] == [rec.id]

        updated = await repo.update(me, rec.id, RecipePatch(title="Renamed", cuisine="thai"), None)
        assert updated is not None and updated.title == "Renamed" and updated.cuisine == "thai"
        assert len(updated.ingredients) == 2

        assert await repo.delete(me, rec.id) is True
        assert await repo.get(me, rec.id) is None

    _run(body)
