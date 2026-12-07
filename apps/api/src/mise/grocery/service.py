"""Build and save a plan's grocery list (SSD 5.3, 8), check items off, and share it (SSD 7).

Prices come from the user's overrides, the unexpired regional cache and the national seed only:
the price service here has no provider, so building a list never calls a model and never writes
the price cache. An ingredient with no such price is listed unpriced.

Callers commit.
"""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol

from mise.db.grocery import GroceryRepo, ShareLink, StoredItem, StoredList
from mise.db.pantry import PantryRepo
from mise.db.prices import PriceRepo
from mise.db.profiles import ProfileRepo
from mise.db.recipes import RecipeRepo
from mise.grocery.builder import PlannedMeal, build_grocery_list
from mise.grocery.share import SHARE_TTL, is_share_token, new_share_token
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
        token_factory: Callable[[], str] = new_share_token,
    ) -> None:
        self._clock = clock
        self._token_factory = token_factory
        self._grocery = grocery
        self._recipes = recipes
        self._pantry = pantry
        self._profiles = profiles
        self._quoter: Quoter = quoter or PriceService(prices, NoProvider(), clock=clock)

    def now(self) -> datetime:
        return self._clock()

    async def get(self, user_id: uuid.UUID, plan_id: uuid.UUID) -> StoredList | None:
        return await self._grocery.get_list(user_id, plan_id)

    async def ensure(self, user_id: uuid.UUID, plan_id: uuid.UUID) -> StoredList:
        """The plan's list, built first if it has none. Raises GroceryError."""
        stored = await self._grocery.get_list(user_id, plan_id)
        return stored if stored is not None else await self.rebuild(user_id, plan_id)

    async def set_checked(
        self, user_id: uuid.UUID, item_id: uuid.UUID, checked: bool
    ) -> StoredItem | None:
        return await self._grocery.set_checked(user_id, item_id, checked)

    async def create_share(self, user_id: uuid.UUID, plan_id: uuid.UUID) -> ShareLink:
        """Share the plan's list (built first if it has none) for 7 days. Calling again while
        the link is live returns the same link. Raises GroceryError."""
        await self.ensure(user_id, plan_id)
        now = self._clock()
        link = await self._grocery.create_share(
            user_id, plan_id, self._token_factory(), now + SHARE_TTL, now
        )
        if link is None:
            raise GroceryError(GroceryError.NOT_FOUND)
        return link

    async def revoke_share(self, user_id: uuid.UUID, plan_id: uuid.UUID) -> bool:
        """Stop sharing. The old link stops working at once. False: the user has no such list."""
        return await self._grocery.revoke_share(user_id, plan_id)

    async def shared(self, token: str) -> StoredList | None:
        """The list behind a live share token; None for unknown, revoked and expired tokens
        alike, so the three cannot be told apart."""
        if not is_share_token(token):
            return None
        return await self._grocery.get_shared(token, self._clock())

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
