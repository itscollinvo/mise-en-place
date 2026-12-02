"""Real-Postgres test for the read-only pool repo. Skipped unless DATABASE_URL points at a database
with supabase/migrations and supabase/seed.sql applied."""

import os
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from mise.db.planner_pool import SqlPoolRepo
from mise.planner.pool import PoolProfile, build_pool
from test_recipes_db import _run

pytestmark = [
    pytest.mark.db,
    pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="DATABASE_URL not set"),
]


async def _recipe(s: AsyncSession, user: uuid.UUID, ingredient: str | None, cook: int) -> uuid.UUID:
    rid = (
        await s.execute(
            text(
                "insert into public.recipes (user_id, title, cook_minutes) "
                "values (:u, 'pool test', :c) returning id"
            ),
            {"u": user, "c": cook},
        )
    ).scalar_one()
    if ingredient:
        await s.execute(
            text(
                "insert into public.recipe_ingredients (recipe_id, ingredient_id, raw_text) "
                "values (:r, (select id from public.ingredients where name = :n), :n)"
            ),
            {"r": rid, "n": ingredient},
        )
    else:
        await s.execute(
            text("insert into public.recipe_ingredients (recipe_id, raw_text) values (:r, 'x')"),
            {"r": rid},
        )
    return rid  # type: ignore[no-any-return]


def test_pool_repo_scopes_to_owner_and_loads_catalog() -> None:
    async def body(s: AsyncSession, me: uuid.UUID, other: uuid.UUID) -> None:
        nutty = await _recipe(s, me, "tahini", 20)
        plain = await _recipe(s, me, "shrimp", 20)
        unknown = await _recipe(s, me, None, 20)
        theirs = await _recipe(s, other, "tahini", 20)
        await s.flush()

        recipes, catalog = await SqlPoolRepo(s).load(me)
        assert {r.id for r in recipes} == {nutty, plain, unknown}
        assert theirs not in {r.id for r in recipes}
        names = {c.name: c for c in catalog.values()}
        assert "sesame" in names["tahini"].allergens
        assert names["shrimp"].category == "meat_seafood"

        result = build_pool(recipes, PoolProfile(me, allergies=frozenset({"sesame"})), catalog)
        assert result.excluded[nutty] == "allergen"
        assert result.excluded[unknown] == "unmatched_with_allergies"
        assert [r.id for r in result.eligible] == [plain]

    _run(body)


def test_catalog_loads_by_ids() -> None:
    async def body(s: AsyncSession, me: uuid.UUID, other: uuid.UUID) -> None:
        await _recipe(s, me, "tahini", 20)
        await s.flush()
        repo = SqlPoolRepo(s)
        _, loaded = await repo.load(me)
        tahini_id = next(i for i, c in loaded.items() if c.name == "tahini")

        assert await repo.catalog([]) == {}
        got = await repo.catalog([tahini_id, uuid.uuid4()])
        assert set(got) == {tahini_id}
        assert "sesame" in got[tahini_id].allergens

    _run(body)
