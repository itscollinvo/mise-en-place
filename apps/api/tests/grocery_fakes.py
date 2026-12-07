"""Fixtures and in-memory stand-ins for the grocery tests. No database, no network."""

import uuid
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal

from mise.db.grocery import PlanForList, PlanMealRef, ShareLink, StoredItem, StoredList
from mise.grocery.aisles import aisle_rank
from mise.grocery.builder import CatalogEntry, GroceryList, PlannedMeal
from mise.pricing.provider import PriceQuote
from mise.schemas.pantry import PantryItemOut
from mise.schemas.recipes import IngredientOut, RecipeOut

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
USER = uuid.UUID("11111111-1111-1111-1111-111111111111")
OTHER = uuid.UUID("22222222-2222-2222-2222-222222222222")

CHICKEN = uuid.UUID(int=10)  # sold by the 3 lb pack
MILK = uuid.UUID(int=11)  # sold by the gallon
SALT = uuid.UUID(int=12)  # a staple
CUMIN = uuid.UUID(int=13)  # sold by weight, recipes use spoons
CILANTRO = uuid.UUID(int=14)  # sold by the bunch
EGGS = uuid.UUID(int=15)  # sold by the dozen
RICE = uuid.UUID(int=16)  # nobody can price it

CATALOG = {
    CHICKEN: CatalogEntry(CHICKEN, "chicken breast", "meat_seafood"),
    MILK: CatalogEntry(MILK, "milk", "dairy_eggs"),
    SALT: CatalogEntry(SALT, "salt", "spices", is_staple=True),
    CUMIN: CatalogEntry(CUMIN, "cumin", "spices"),
    CILANTRO: CatalogEntry(CILANTRO, "cilantro", "produce"),
    EGGS: CatalogEntry(EGGS, "egg", "dairy_eggs"),
    RICE: CatalogEntry(RICE, "white rice", "pantry_dry"),
}


def quote(iid: uuid.UUID, size: str, unit: str, cents: int, source: str = "seed") -> PriceQuote:
    return PriceQuote(
        ingredient_id=iid,
        package_price_cents=cents,
        package_size=Decimal(size),
        package_unit=unit,
        source=source,  # type: ignore[arg-type]
        confidence=0.4,
    )


QUOTES = {
    q.ingredient_id: q
    for q in (
        quote(CHICKEN, "3", "lb", 1299),
        quote(MILK, "1", "gal", 399),
        quote(SALT, "26", "oz", 99),
        quote(CUMIN, "2", "oz", 349),
        quote(CILANTRO, "1", "bunch", 99),
        quote(EGGS, "1", "dozen", 450),
    )
}


def line(
    iid: uuid.UUID | None,
    qty: str | None,
    unit: str | None,
    *,
    raw: str | None = None,
    optional: bool = False,
) -> IngredientOut:
    return IngredientOut(
        id=uuid.uuid4(),
        position=1,
        raw_text=raw or "ingredient",
        qty=None if qty is None else Decimal(qty),
        unit=unit,
        prep_note=None,
        optional=optional,
        ingredient_id=iid,
        canonical_name=CATALOG[iid].name if iid in CATALOG else None,
        match_status="matched" if iid else "unmatched",
    )


def recipe(index: int, lines: Sequence[IngredientOut], *, servings: int | None = 2) -> RecipeOut:
    return RecipeOut.model_validate(
        {
            "id": uuid.UUID(int=1000 + index),
            "title": f"Dinner {index}",
            "source_type": "manual",
            "source_url": None,
            "platform": None,
            "author_handle": None,
            "servings": servings,
            "cuisine": None,
            "flavor_tags": [],
            "texture_tags": [],
            "cook_minutes": 30,
            "yields_leftovers": False,
            "leftover_servings": None,
            "leftover_base_tag": None,
            "consumes_leftover_tag": None,
            "image_path": None,
            "extraction_confidence": None,
            "notes": None,
            "est_cost_cents": None,
            "created_at": NOW,
            "updated_at": NOW,
            "ingredients": [line_.model_dump() for line_ in lines],
            "steps": [],
        }
    )


def meal(day: int, r: RecipeOut, servings: int = 2) -> PlannedMeal:
    return PlannedMeal(uuid.UUID(int=5000 + day), day, r, servings)


def held(iid: uuid.UUID, qty: str | None, unit: str | None) -> PantryItemOut:
    return PantryItemOut(
        id=uuid.uuid4(),
        ingredient_id=iid,
        name=CATALOG[iid].name,
        is_staple=CATALOG[iid].is_staple,
        quantity=None if qty is None else Decimal(qty),
        unit=unit,
        updated_at=NOW,
    )


class FakeGroceryRepo:
    """The grocery repo in memory: plans and the catalog are set up by the test."""

    def __init__(self) -> None:
        self.plans: dict[tuple[uuid.UUID, uuid.UUID], PlanForList] = {}
        self.catalog_rows = dict(CATALOG)
        self.lists: dict[tuple[uuid.UUID, uuid.UUID], StoredList] = {}
        self.saves = 0

    def add_plan(
        self, owner: uuid.UUID, meals: Sequence[PlanMealRef], status: str = "ready"
    ) -> uuid.UUID:
        plan_id = uuid.uuid4()
        self.plans[owner, plan_id] = PlanForList(plan_id, status, tuple(meals))
        return plan_id

    async def load_plan(self, user_id: uuid.UUID, plan_id: uuid.UUID) -> PlanForList | None:
        return self.plans.get((user_id, plan_id))

    async def catalog(
        self, ids: "Sequence[uuid.UUID] | set[uuid.UUID]"
    ) -> dict[uuid.UUID, CatalogEntry]:
        return {i: self.catalog_rows[i] for i in ids if i in self.catalog_rows}

    async def get_list(self, user_id: uuid.UUID, plan_id: uuid.UUID) -> StoredList | None:
        return self.lists.get((user_id, plan_id))

    def check(self, user_id: uuid.UUID, plan_id: uuid.UUID, name: str) -> None:
        stored = self.lists[user_id, plan_id]
        items = tuple(
            replace(i, checked=True) if i.display_name == name else i for i in stored.items
        )
        self.lists[user_id, plan_id] = replace(stored, items=items)

    async def set_checked(
        self, user_id: uuid.UUID, item_id: uuid.UUID, checked: bool
    ) -> StoredItem | None:
        for (owner, plan_id), stored in self.lists.items():
            if owner != user_id:
                continue
            for item in stored.items:
                if item.id == item_id:
                    changed = replace(item, checked=checked)
                    self.lists[owner, plan_id] = replace(
                        stored,
                        items=tuple(changed if i.id == item_id else i for i in stored.items),
                    )
                    return changed
        return None

    async def create_share(
        self,
        user_id: uuid.UUID,
        plan_id: uuid.UUID,
        token: str,
        expires_at: datetime,
        now: datetime,
    ) -> ShareLink | None:
        stored = self.lists.get((user_id, plan_id))
        if stored is None:
            return None
        if stored.share_token and stored.share_expires_at and stored.share_expires_at > now:
            return ShareLink(stored.share_token, stored.share_expires_at, False)
        self.lists[user_id, plan_id] = replace(
            stored, share_token=token, share_expires_at=expires_at
        )
        return ShareLink(token, expires_at, True)

    async def revoke_share(self, user_id: uuid.UUID, plan_id: uuid.UUID) -> bool:
        stored = self.lists.get((user_id, plan_id))
        if stored is None:
            return False
        self.lists[user_id, plan_id] = replace(stored, share_token=None, share_expires_at=None)
        return True

    async def get_shared(self, token: str, now: datetime) -> StoredList | None:
        for stored in self.lists.values():
            if (
                stored.share_token == token
                and stored.share_expires_at is not None
                and stored.share_expires_at > now
            ):
                return stored
        return None

    async def save_list(
        self, user_id: uuid.UUID, plan_id: uuid.UUID, built: GroceryList
    ) -> StoredList:
        self.saves += 1
        earlier = self.lists.get((user_id, plan_id))
        before = {
            (i.ingredient_id, i.display_name.casefold(), i.unit): i
            for i in (earlier.items if earlier else ())
        }
        items = []
        for it in built.items:
            prior = before.get((it.ingredient_id, it.display_name.casefold(), it.unit))
            items.append(
                StoredItem(
                    id=prior.id if prior else uuid.uuid4(),
                    ingredient_id=it.ingredient_id,
                    display_name=it.display_name,
                    qty=it.qty,
                    unit=it.unit,
                    needed_qty=it.needed_qty,
                    est_cost_cents=it.est_cost_cents,
                    category=it.category,
                    in_pantry=it.in_pantry,
                    checked=bool(prior and prior.checked),
                    used_by=it.used_by,
                )
            )
        items.sort(key=lambda i: (aisle_rank(i.category), i.display_name.casefold()))
        stored = StoredList(
            earlier.id if earlier else uuid.uuid4(),
            plan_id,
            built.total_est_cents,
            earlier.created_at if earlier else NOW,
            tuple(items),
            earlier.share_token if earlier else None,  # a rebuild leaves the share alone
            earlier.share_expires_at if earlier else None,
        )
        self.lists[user_id, plan_id] = stored
        return stored


class FakeRecipeRepo:
    def __init__(self, recipes: Sequence[RecipeOut]) -> None:
        self.recipes = {r.id: r for r in recipes}

    async def get(self, user_id: uuid.UUID, recipe_id: uuid.UUID) -> RecipeOut | None:
        return self.recipes.get(recipe_id)
