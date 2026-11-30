"""Real-Postgres tests for the pantry repo. Skipped unless DATABASE_URL points at a database with
supabase/migrations and supabase/seed.sql applied."""

import asyncio
import os
import uuid
from collections.abc import Awaitable, Callable
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from mise.db.engine import to_async_url
from mise.db.pantry import DuplicatePantryItem, SqlPantryRepo, UnknownIngredient
from mise.schemas.pantry import PantryItemIn, PantryItemPatch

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


def test_pantry_owner_filter_and_rules() -> None:
    async def body(s: AsyncSession, me: uuid.UUID, other: uuid.UUID) -> None:
        ids = list(
            (await s.execute(text("select id from public.ingredients order by name limit 3")))
            .scalars()
            .all()
        )
        repo = SqlPantryRepo(s)
        first = await repo.create(
            me, PantryItemIn(ingredient_id=ids[0], quantity=Decimal("1.5"), unit="cup")
        )
        await repo.create(me, PantryItemIn(ingredient_id=ids[1]))
        await repo.create(other, PantryItemIn(ingredient_id=ids[2]))

        with pytest.raises(DuplicatePantryItem):
            await repo.create(me, PantryItemIn(ingredient_id=ids[0]))
        with pytest.raises(UnknownIngredient):
            await repo.create(me, PantryItemIn(ingredient_id=uuid.uuid4()))

        mine = await repo.list_page(me, 10, None)
        assert [i.ingredient_id for i in mine] == ids[:2]  # sorted by name, caller's only
        assert await repo.list_page(me, 10, (mine[0].name, mine[0].id)) == mine[1:]

        # Another user cannot touch my item; it looks missing.
        assert await repo.update(other, first.id, PantryItemPatch(quantity=Decimal("9"))) is None
        assert await repo.delete(other, first.id) is False
        updated = await repo.update(me, first.id, PantryItemPatch(unit=None))
        assert updated is not None
        assert (updated.quantity, updated.unit) == (Decimal("1.5"), None)
        assert await repo.delete(me, first.id) is True
        assert await repo.delete(me, first.id) is False

    _run(body)
