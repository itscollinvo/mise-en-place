"""Recipe persistence.

SECURITY: the service role bypasses RLS, so every query here filters on the owning `user_id`
(taken from the verified JWT by the router). Child rows are only reached through a recipe row
that was first matched on `(id, user_id)`.
"""

import uuid
from dataclasses import asdict, dataclass
from typing import Annotated, Any, Protocol

from fastapi import Depends
from sqlalchemy import delete, func, insert, select, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from mise.db.models import Ingredient, Recipe, RecipeIngredient, RecipeStep
from mise.db.session import get_session
from mise.recipes.cursor import Cursor
from mise.schemas.recipes import (
    IngredientIn,
    IngredientOut,
    Platform,
    RecipeCreate,
    RecipeOut,
    RecipePatch,
    RecipeSummary,
    SourceType,
    StepOut,
)


class RecipeInUse(Exception):
    """The recipe is referenced by a meal plan and cannot be deleted."""


@dataclass(frozen=True)
class RecipeSource:
    source_type: SourceType = "manual"
    source_url: str | None = None
    source_url_hash: str | None = None
    platform: Platform | None = None
    author_handle: str | None = None
    extraction_confidence: float | None = None


@dataclass(frozen=True)
class ResolvedIngredient:
    """An ingredient line plus its canonical match (None keeps only raw_text)."""

    item: IngredientIn
    ingredient_id: uuid.UUID | None


class RecipeRepo(Protocol):
    async def list_page(
        self,
        user_id: uuid.UUID,
        *,
        limit: int,
        after: Cursor | None = None,
        cuisine: str | None = None,
        q: str | None = None,
        source_type: str | None = None,
    ) -> list[RecipeSummary]: ...

    async def get(self, user_id: uuid.UUID, recipe_id: uuid.UUID) -> RecipeOut | None: ...

    async def create(
        self,
        user_id: uuid.UUID,
        data: RecipeCreate,
        ingredients: list[ResolvedIngredient],
        *,
        source: RecipeSource = RecipeSource(),
    ) -> RecipeOut: ...

    async def update(
        self,
        user_id: uuid.UUID,
        recipe_id: uuid.UUID,
        patch: RecipePatch,
        ingredients: list[ResolvedIngredient] | None,
    ) -> RecipeOut | None: ...

    async def delete(self, user_id: uuid.UUID, recipe_id: uuid.UUID) -> bool: ...


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class SqlRecipeRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_page(
        self,
        user_id: uuid.UUID,
        *,
        limit: int,
        after: Cursor | None = None,
        cuisine: str | None = None,
        q: str | None = None,
        source_type: str | None = None,
    ) -> list[RecipeSummary]:
        stmt = select(Recipe).where(Recipe.user_id == user_id)
        if cuisine:
            stmt = stmt.where(func.lower(Recipe.cuisine) == cuisine.lower())
        if source_type:
            stmt = stmt.where(Recipe.source_type == source_type)
        if q:
            stmt = stmt.where(Recipe.title.ilike(f"%{_escape_like(q)}%", escape="\\"))
        if after:
            stmt = stmt.where(
                tuple_(Recipe.created_at, Recipe.id) < tuple_(after.created_at, after.id)
            )
        stmt = stmt.order_by(Recipe.created_at.desc(), Recipe.id.desc()).limit(limit)
        rows = (await self._session.scalars(stmt)).all()
        return [RecipeSummary.model_validate(r) for r in rows]

    async def get(self, user_id: uuid.UUID, recipe_id: uuid.UUID) -> RecipeOut | None:
        recipe = await self._session.scalar(
            select(Recipe).where(Recipe.id == recipe_id, Recipe.user_id == user_id),
            execution_options={"populate_existing": True},
        )
        return await self._load(recipe) if recipe else None

    async def create(
        self,
        user_id: uuid.UUID,
        data: RecipeCreate,
        ingredients: list[ResolvedIngredient],
        *,
        source: RecipeSource = RecipeSource(),
    ) -> RecipeOut:
        values = data.model_dump(exclude={"ingredients", "steps"})
        recipe = Recipe(user_id=user_id, **asdict(source), **values)
        self._session.add(recipe)
        await self._session.flush()
        await self._insert_children(recipe.id, ingredients, [s.model_dump() for s in data.steps])
        return await self._load(recipe)

    async def update(
        self,
        user_id: uuid.UUID,
        recipe_id: uuid.UUID,
        patch: RecipePatch,
        ingredients: list[ResolvedIngredient] | None,
    ) -> RecipeOut | None:
        fields: dict[str, Any] = patch.model_dump(
            exclude_unset=True, exclude={"ingredients", "steps"}
        )
        found = await self._session.scalar(
            update(Recipe)
            .where(Recipe.id == recipe_id, Recipe.user_id == user_id)
            .values(**fields, updated_at=func.now())
            .returning(Recipe.id),
        )
        if found is None:
            return None
        if ingredients is not None:
            await self._session.execute(
                delete(RecipeIngredient).where(RecipeIngredient.recipe_id == recipe_id)
            )
            await self._insert_ingredients(recipe_id, ingredients)
        if patch.steps is not None:
            await self._session.execute(delete(RecipeStep).where(RecipeStep.recipe_id == recipe_id))
            await self._insert_steps(recipe_id, [s.model_dump() for s in patch.steps])
        return await self.get(user_id, recipe_id)

    async def delete(self, user_id: uuid.UUID, recipe_id: uuid.UUID) -> bool:
        try:
            async with self._session.begin_nested():
                deleted = await self._session.scalar(
                    delete(Recipe)
                    .where(Recipe.id == recipe_id, Recipe.user_id == user_id)
                    .returning(Recipe.id)
                )
        except IntegrityError as exc:
            raise RecipeInUse from exc
        return deleted is not None

    async def _insert_children(
        self,
        recipe_id: uuid.UUID,
        ingredients: list[ResolvedIngredient],
        steps: list[dict[str, Any]],
    ) -> None:
        await self._insert_ingredients(recipe_id, ingredients)
        await self._insert_steps(recipe_id, steps)

    async def _insert_ingredients(
        self, recipe_id: uuid.UUID, ingredients: list[ResolvedIngredient]
    ) -> None:
        rows = [
            {
                "recipe_id": recipe_id,
                "ingredient_id": r.ingredient_id,
                "raw_text": r.item.raw_text,
                "qty": r.item.qty,
                "unit": r.item.unit,
                "prep_note": r.item.prep_note,
                "optional": r.item.optional,
                "position": i,
            }
            for i, r in enumerate(ingredients)
        ]
        if rows:
            await self._session.execute(insert(RecipeIngredient), rows)

    async def _insert_steps(self, recipe_id: uuid.UUID, steps: list[dict[str, Any]]) -> None:
        rows = [
            {
                "recipe_id": recipe_id,
                "position": i,
                "text": s["text"],
                "timer_seconds": s["timer_seconds"],
            }
            for i, s in enumerate(steps)
        ]
        if rows:
            await self._session.execute(insert(RecipeStep), rows)

    async def _load(self, recipe: Recipe) -> RecipeOut:
        ing_rows = await self._session.execute(
            select(RecipeIngredient, Ingredient.name)
            .outerjoin(Ingredient, Ingredient.id == RecipeIngredient.ingredient_id)
            .where(RecipeIngredient.recipe_id == recipe.id)
            .order_by(RecipeIngredient.position, RecipeIngredient.id),
            execution_options={"populate_existing": True},
        )
        steps = (
            await self._session.scalars(
                select(RecipeStep)
                .where(RecipeStep.recipe_id == recipe.id)
                .order_by(RecipeStep.position, RecipeStep.id),
                execution_options={"populate_existing": True},
            )
        ).all()
        await self._session.refresh(recipe)
        return RecipeOut(
            id=recipe.id,
            title=recipe.title,
            source_type=recipe.source_type,  # type: ignore[arg-type]
            source_url=recipe.source_url,
            platform=recipe.platform,  # type: ignore[arg-type]
            author_handle=recipe.author_handle,
            servings=recipe.servings,
            cuisine=recipe.cuisine,
            flavor_tags=list(recipe.flavor_tags),
            texture_tags=list(recipe.texture_tags),
            cook_minutes=recipe.cook_minutes,
            yields_leftovers=recipe.yields_leftovers,
            leftover_servings=recipe.leftover_servings,
            leftover_base_tag=recipe.leftover_base_tag,
            consumes_leftover_tag=recipe.consumes_leftover_tag,
            image_path=recipe.image_path,
            extraction_confidence=recipe.extraction_confidence,
            notes=recipe.notes,
            est_cost_cents=recipe.est_cost_cents,
            created_at=recipe.created_at,
            updated_at=recipe.updated_at,
            ingredients=[
                IngredientOut(
                    id=ri.id,
                    position=ri.position,
                    raw_text=ri.raw_text,
                    qty=ri.qty,
                    unit=ri.unit,
                    prep_note=ri.prep_note,
                    optional=ri.optional,
                    ingredient_id=ri.ingredient_id,
                    canonical_name=name,
                    match_status="matched" if ri.ingredient_id else "unmatched",
                )
                for ri, name in ing_rows
            ],
            steps=[
                StepOut(id=s.id, position=s.position, text=s.text, timer_seconds=s.timer_seconds)
                for s in steps
            ],
        )


def get_recipe_repo(session: Annotated[AsyncSession, Depends(get_session)]) -> RecipeRepo:
    return SqlRecipeRepo(session)
