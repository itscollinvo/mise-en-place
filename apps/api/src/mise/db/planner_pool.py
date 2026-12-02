"""Read-only queries for the planner candidate pool. Never writes. The API uses the service role
(RLS does not apply), so every recipe query filters on the caller's user_id."""

import uuid
from collections import defaultdict
from collections.abc import Iterable
from typing import Annotated, Protocol

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mise.db.models import Ingredient, Recipe, RecipeIngredient
from mise.db.session import get_session
from mise.planner.diet import CatalogIngredient
from mise.planner.pool import PoolRecipe


class PoolRepo(Protocol):
    async def load(
        self, user_id: uuid.UUID
    ) -> tuple[list[PoolRecipe], dict[uuid.UUID, CatalogIngredient]]:
        """The caller's recipes with their ingredient lines, plus the matched catalog rows."""
        ...


class SqlPoolRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def load(
        self, user_id: uuid.UUID
    ) -> tuple[list[PoolRecipe], dict[uuid.UUID, CatalogIngredient]]:
        recipes = (
            await self._session.execute(
                select(Recipe.id, Recipe.user_id, Recipe.cook_minutes)
                .where(Recipe.user_id == user_id)
                .order_by(Recipe.created_at, Recipe.id)
            )
        ).all()
        lines: dict[uuid.UUID, list[uuid.UUID | None]] = defaultdict(list)
        line_rows = await self._session.execute(
            select(RecipeIngredient.recipe_id, RecipeIngredient.ingredient_id)
            .join(Recipe, Recipe.id == RecipeIngredient.recipe_id)
            .where(Recipe.user_id == user_id)
        )
        for recipe_id, ingredient_id in line_rows:
            lines[recipe_id].append(ingredient_id)
        ids = {i for ings in lines.values() for i in ings if i is not None}
        catalog = await self.catalog(ids)
        pool = [PoolRecipe(r.id, r.user_id, r.cook_minutes, tuple(lines[r.id])) for r in recipes]
        return pool, catalog

    async def catalog(self, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, CatalogIngredient]:
        """Catalog rows for the given canonical ingredient ids (the catalog is global)."""
        wanted = set(ids)
        if not wanted:
            return {}
        rows = await self._session.scalars(select(Ingredient).where(Ingredient.id.in_(wanted)))
        return {
            r.id: CatalogIngredient(r.id, r.name, r.category, frozenset(r.allergens or ()))
            for r in rows
        }


def get_pool_repo(session: Annotated[AsyncSession, Depends(get_session)]) -> PoolRepo:
    return SqlPoolRepo(session)
