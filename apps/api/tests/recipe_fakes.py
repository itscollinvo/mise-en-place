"""In-memory fakes for the recipe router tests (no database, no network)."""

import uuid
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta

from mise.db.recipes import RecipeInUse, RecipeSource, ResolvedIngredient
from mise.planner.diet import CatalogIngredient
from mise.recipes.canonicalize import Candidate
from mise.recipes.cursor import Cursor
from mise.schemas.recipes import (
    IngredientOut,
    RecipeCreate,
    RecipeOut,
    RecipePatch,
    RecipeSummary,
    StepOut,
)

_EPOCH = datetime(2026, 1, 1, tzinfo=UTC)


class FakeMatcher:
    """Exact names only; `similar` maps a query to canned trigram candidates."""

    def __init__(
        self,
        exact: dict[str, uuid.UUID],
        names: dict[uuid.UUID, str] | None = None,
        similar: dict[str, list[Candidate]] | None = None,
    ) -> None:
        self.exact = exact
        self.similar = similar or {}
        self.queried: list[list[str]] = []

    async def find_exact(self, keys: Sequence[str]) -> dict[str, uuid.UUID]:
        self.queried.append(list(keys))
        return {k: v for k, v in self.exact.items() if k in keys}

    async def find_similar(self, name: str, limit: int = 5) -> list[Candidate]:
        return self.similar.get(name, [])


class FakeCatalogLoader:
    def __init__(self, rows: dict[uuid.UUID, CatalogIngredient]) -> None:
        self.rows = rows

    async def catalog(self, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, CatalogIngredient]:
        wanted = set(ids)
        return {i: r for i, r in self.rows.items() if i in wanted}


class FakeRecipeRepo:
    def __init__(self, catalog: dict[uuid.UUID, str] | None = None) -> None:
        self.rows: dict[uuid.UUID, tuple[uuid.UUID, RecipeOut]] = {}  # id -> (owner, recipe)
        self.catalog = catalog or {}
        self.in_use: set[uuid.UUID] = set()
        self._tick = 0

    def _now(self) -> datetime:
        self._tick += 1
        return _EPOCH + timedelta(seconds=self._tick)

    def _ingredients(self, items: list[ResolvedIngredient]) -> list[IngredientOut]:
        return [
            IngredientOut(
                id=uuid.uuid4(),
                position=i,
                raw_text=r.item.raw_text,
                qty=r.item.qty,
                unit=r.item.unit,
                prep_note=r.item.prep_note,
                optional=r.item.optional,
                ingredient_id=r.ingredient_id,
                canonical_name=self.catalog.get(r.ingredient_id) if r.ingredient_id else None,
                match_status="matched" if r.ingredient_id else "unmatched",
            )
            for i, r in enumerate(items)
        ]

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
        mine = [r for owner, r in self.rows.values() if owner == user_id]
        if cuisine:
            mine = [r for r in mine if (r.cuisine or "").lower() == cuisine.lower()]
        if q:
            mine = [r for r in mine if q.lower() in r.title.lower()]
        if source_type:
            mine = [r for r in mine if r.source_type == source_type]
        mine.sort(key=lambda r: (r.created_at, r.id), reverse=True)
        if after:
            mine = [r for r in mine if (r.created_at, r.id) < (after.created_at, after.id)]
        return [RecipeSummary.model_validate(r.model_dump()) for r in mine[:limit]]

    async def get(self, user_id: uuid.UUID, recipe_id: uuid.UUID) -> RecipeOut | None:
        row = self.rows.get(recipe_id)
        return row[1] if row and row[0] == user_id else None

    async def create(
        self,
        user_id: uuid.UUID,
        data: RecipeCreate,
        ingredients: list[ResolvedIngredient],
        *,
        source: RecipeSource | None = None,
    ) -> RecipeOut:
        source = source or RecipeSource()
        now = self._now()
        recipe = RecipeOut(
            id=uuid.uuid4(),
            source_type=source.source_type,
            source_url=source.source_url,
            platform=source.platform,
            author_handle=source.author_handle,
            image_path=None,
            extraction_confidence=source.extraction_confidence,
            est_cost_cents=None,
            created_at=now,
            updated_at=now,
            ingredients=self._ingredients(ingredients),
            steps=[
                StepOut(id=uuid.uuid4(), position=i, text=s.text, timer_seconds=s.timer_seconds)
                for i, s in enumerate(data.steps)
            ],
            **data.model_dump(exclude={"ingredients", "steps"}),
        )
        self.rows[recipe.id] = (user_id, recipe)
        return recipe

    async def update(
        self,
        user_id: uuid.UUID,
        recipe_id: uuid.UUID,
        patch: RecipePatch,
        ingredients: list[ResolvedIngredient] | None,
    ) -> RecipeOut | None:
        current = await self.get(user_id, recipe_id)
        if current is None:
            return None
        changes = patch.model_dump(exclude_unset=True, exclude={"ingredients", "steps"})
        changes["updated_at"] = self._now()
        if ingredients is not None:
            changes["ingredients"] = self._ingredients(ingredients)
        if patch.steps is not None:
            changes["steps"] = [
                StepOut(id=uuid.uuid4(), position=i, text=s.text, timer_seconds=s.timer_seconds)
                for i, s in enumerate(patch.steps)
            ]
        updated = current.model_copy(update=changes)
        self.rows[recipe_id] = (user_id, updated)
        return updated

    async def delete(self, user_id: uuid.UUID, recipe_id: uuid.UUID) -> bool:
        if await self.get(user_id, recipe_id) is None:
            return False
        if recipe_id in self.in_use:
            raise RecipeInUse
        del self.rows[recipe_id]
        return True
