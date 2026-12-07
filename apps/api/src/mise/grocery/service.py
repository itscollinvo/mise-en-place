"""Build and save a plan's grocery list (SSD 5.3, 8).

Prices come from the user's overrides, the unexpired regional cache and the national seed only:
the price service here has no provider, so building a list never calls a model and never writes
the price cache. An ingredient with no such price is listed unpriced.

Callers commit.
"""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol

from mise.db.grocery import GroceryRepo, StoredList
from mise.db.pantry import PantryRepo
from mise.db.prices import PriceRepo
from mise.db.profiles import ProfileRepo
from mise.db.recipes import RecipeRepo
from mise.grocery.builder import PlannedMeal, build_grocery_list
from mise.pricing.provider import NoProvider, PriceQuote
from mise.pricing.service import NATIONAL_REGION, PriceService
from mise.schemas.recipes import RecipeOut

LISTABLE_STATUSES = ("ready", "active")
MAX_PANTRY_ITEMS = 500


class GroceryError(Exception):
    """A list could not be built. `code` is one of the constants below."""

    NOT_FOUND = "not_found"
    NOT_READY = "plan_not_ready"
    RECIPE_MISSING = "recipe_missing"

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Quoter(Protocol):
    async def quote(
        self, user_id: uuid.UUID, ingredient_ids: list[uuid.UUID], zip3: str
    ) -> list[PriceQuote]: ...


class GroceryService:
    def __init__(
        self,
        grocery: GroceryRepo,
        recipes: RecipeRepo,
        pantry: PantryRepo,
        profiles: ProfileRepo,
        prices: PriceRepo,
        *,
        quoter: Quoter | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._grocery = grocery
        self._recipes = recipes
        self._pantry = pantry
        self._profiles = profiles
        self._quoter: Quoter = quoter or PriceService(prices, NoProvider(), clock=clock)

    async def get(self, user_id: uuid.UUID, plan_id: uuid.UUID) -> StoredList | None:
        return await self._grocery.get_list(user_id, plan_id)

    async def rebuild(self, user_id: uuid.UUID, plan_id: uuid.UUID) -> StoredList:
        """Build the plan's list from its meals, the pantry and seeded or cached prices, and save
        it over any earlier list (checked items stay checked). Raises GroceryError."""
        plan = await self._grocery.load_plan(user_id, plan_id)
        if plan is None:
            raise GroceryError(GroceryError.NOT_FOUND)
        if plan.status not in LISTABLE_STATUSES or not plan.meals:
            raise GroceryError(GroceryError.NOT_READY)

        details: dict[uuid.UUID, RecipeOut] = {}
        for ref in plan.meals:
            if ref.recipe_id not in details:
                recipe = await self._recipes.get(user_id, ref.recipe_id)
                if recipe is None:
                    raise GroceryError(GroceryError.RECIPE_MISSING)
                details[ref.recipe_id] = recipe
        meals = [
            PlannedMeal(
                ref.id,
                ref.day,
                details[ref.recipe_id],
                ref.servings or details[ref.recipe_id].servings or 1,
            )
            for ref in plan.meals
        ]

        profile = await self._profiles.get(user_id)
        zip3 = ((profile.zip if profile else None) or "")[:3] or NATIONAL_REGION
        pantry = {
            item.ingredient_id: item
            for item in await self._pantry.list_page(user_id, MAX_PANTRY_ITEMS, None)
        }
        ids = list(
            dict.fromkeys(
                line.ingredient_id
                for meal in meals
                for line in meal.recipe.ingredients
                if line.ingredient_id is not None
            )
        )
        catalog = await self._grocery.catalog(ids)
        quotes = {q.ingredient_id: q for q in await self._quoter.quote(user_id, ids, zip3)}
        built = build_grocery_list(meals, catalog, quotes, pantry)
        return await self._grocery.save_list(user_id, plan_id, built)
