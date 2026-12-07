"""Build a grocery list from a planned week. Pure: no database, no network, no clock.

For each ingredient the week's recipe quantities are scaled to each meal's servings, converted
into the ingredient's purchase unit, summed, reduced by the pantry and rounded up to whole
packages with `purchase_line` (the same math the planner prices the week with). It follows the
planner's quantity rules so a list totals what the plan promised: optional lines and lines with
no quantity add no demand, each meal's demand is rounded up and pantry stock down to 3 decimal
places, and a pantry entry with no quantity covers the ingredient fully.

What does not fit the price model is kept on the list instead of dropped, as a line without a
cost: ingredients no one can price, quantities in a unit that cannot convert to the package unit
(a tablespoon of something sold by the pound), and recipe lines that never matched the catalog.

Staples (salt, oil) are assumed to be on hand: they are listed as `in_pantry` at no cost and are
paid for by the weekly staples allowance in the total.
"""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from mise.grocery.aisles import OTHER_AISLE, aisle_of, aisle_rank
from mise.pricing.packages import (
    STAPLES_ALLOWANCE_CENTS,
    UnitError,
    convert,
    normalize_unit,
    purchase_line,
)
from mise.pricing.provider import PriceQuote, PriceSource
from mise.recipes.scale import scale_qty
from mise.schemas.pantry import PantryItemIn, PantryItemOut
from mise.schemas.recipes import IngredientOut, RecipeOut

_MILLI = Decimal("0.001")
_ZERO = Decimal(0)


@dataclass(frozen=True)
class PlannedMeal:
    """One plan_meals row. `servings` already includes any leftover batch."""

    id: uuid.UUID
    day: int
    recipe: RecipeOut
    servings: int


@dataclass(frozen=True)
class CatalogEntry:
    """What the list needs to know about a canonical ingredient."""

    id: uuid.UUID
    name: str
    category: str | None
    is_staple: bool = False


@dataclass(frozen=True)
class GroceryLine:
    """One grocery_items row, plus what the table has no column for."""

    ingredient_id: uuid.UUID | None
    display_name: str
    qty: Decimal | None  # the purchase quantity (whole packages) when there is something to buy
    unit: str | None
    needed_qty: Decimal | None  # the recipes' total, before the pantry
    est_cost_cents: int | None  # None: not priced. 0: nothing to buy
    category: str
    in_pantry: bool  # nothing to buy: the pantry covers it, or it is a staple
    used_by: tuple[uuid.UUID, ...]  # plan_meals ids in day order
    packages: int = 0
    leftover_qty: Decimal = _ZERO  # what is left of the last package after the week
    price_source: PriceSource | None = None


@dataclass(frozen=True)
class GroceryList:
    items: tuple[GroceryLine, ...]  # in aisle order, then by name
    purchases_cents: int  # the priced items
    staples_allowance_cents: int
    total_est_cents: int  # purchases plus the allowance: the plan's total_est_cents
    unpriced_count: int  # items to buy that could not be priced


def build_grocery_list(
    meals: Sequence[PlannedMeal],
    catalog: Mapping[uuid.UUID, CatalogEntry],
    quotes: Mapping[uuid.UUID, PriceQuote],
    pantry: Mapping[uuid.UUID, PantryItemOut | PantryItemIn],
    *,
    staples_allowance_cents: int = STAPLES_ALLOWANCE_CENTS,
) -> GroceryList:
    """The week's list. `quotes` and `pantry` are keyed by ingredient id; an ingredient with no
    quote is listed unpriced. Meals are used in day order."""
    demands = _Demands()
    for meal in sorted(meals, key=lambda m: (m.day, str(m.id))):
        for line in meal.recipe.ingredients:
            demands.add(meal, line, quotes)

    items: list[GroceryLine] = []
    for ingredient in demands.ingredients.values():
        items.extend(_resolve(ingredient, catalog, quotes, pantry))
    for raw in demands.raw.values():
        items.append(_raw_line(raw))

    items.sort(
        key=lambda i: (
            aisle_rank(i.category),
            i.display_name.casefold(),
            i.unit or "",
            str(i.ingredient_id or ""),
        )
    )
    purchases = sum(i.est_cost_cents or 0 for i in items)
    return GroceryList(
        items=tuple(items),
        purchases_cents=purchases,
        staples_allowance_cents=staples_allowance_cents,
        total_est_cents=purchases + staples_allowance_cents,
        unpriced_count=sum(1 for i in items if i.est_cost_cents is None),
    )


@dataclass
class _Bucket:
    """Demand for one ingredient in one unit (and the units that convert to it)."""

    unit: str | None  # None: the recipe gave a quantity without a unit
    qty: Decimal = _ZERO
    meals: dict[uuid.UUID, None] = field(default_factory=dict)  # ordered set of meal ids


@dataclass
class _Ingredient:
    id: uuid.UUID
    fallback_name: str
    purchase_unit: str | None  # the quote's package unit
    buckets: list[_Bucket] = field(default_factory=list)
    unquantified: dict[uuid.UUID, None] = field(default_factory=dict)


@dataclass
class _Raw:
    """A recipe line that never matched the catalog, merged by text and unit."""

    name: str
    unit: str | None
    qty: Decimal | None = None
    meals: dict[uuid.UUID, None] = field(default_factory=dict)


class _Demands:
    def __init__(self) -> None:
        self.ingredients: dict[uuid.UUID, _Ingredient] = {}
        self.raw: dict[tuple[str, str | None], _Raw] = {}

    def add(
        self, meal: PlannedMeal, line: IngredientOut, quotes: Mapping[uuid.UUID, PriceQuote]
    ) -> None:
        if line.optional or line.qty == 0:
            return
        qty = line.qty
        if qty is not None and meal.recipe.servings is not None:
            qty = scale_qty(qty, meal.recipe.servings, meal.servings)
        if qty == 0:
            return
        unit = _clean_unit(line.unit)
        if line.ingredient_id is None:
            self._add_raw(meal, line, qty, unit)
            return
        iid = line.ingredient_id
        quote = quotes.get(iid)
        ingredient = self.ingredients.setdefault(
            iid,
            _Ingredient(
                iid,
                line.canonical_name or line.raw_text or "item",
                _known_unit(quote.package_unit) if quote else None,
            ),
        )
        if qty is None:
            ingredient.unquantified[meal.id] = None
            return
        _add_quantity(ingredient, meal.id, qty, unit)

    def _add_raw(
        self, meal: PlannedMeal, line: IngredientOut, qty: Decimal | None, unit: str | None
    ) -> None:
        name = " ".join((line.raw_text or "item").split())
        key = (name.casefold(), unit)
        raw = self.raw.setdefault(key, _Raw(name, unit))
        if qty is not None:
            raw.qty = (raw.qty or _ZERO) + qty
        raw.meals[meal.id] = None


def _clean_unit(unit: str | None) -> str | None:
    """The canonical spelling when the unit is known, otherwise the trimmed text as written."""
    if unit is None or not unit.strip():
        return None
    try:
        return normalize_unit(unit)
    except UnitError:
        return " ".join(unit.strip().lower().split())


def _known_unit(unit: str) -> str | None:
    try:
        return normalize_unit(unit)
    except UnitError:
        return None


def _add_quantity(
    ingredient: _Ingredient, meal_id: uuid.UUID, qty: Decimal, unit: str | None
) -> None:
    """Add a meal's demand to the bucket its unit converts into, rounded up to 3 places."""
    if ingredient.purchase_unit is not None and not ingredient.buckets:
        ingredient.buckets.append(_Bucket(ingredient.purchase_unit))
    for bucket in ingredient.buckets:
        if bucket.unit is None or unit is None:
            if bucket.unit == unit:
                _credit(bucket, meal_id, qty)
                return
            continue
        try:
            converted = convert(qty, unit, bucket.unit)
        except UnitError:
            continue
        _credit(bucket, meal_id, converted)
        return
    bucket = _Bucket(unit)
    ingredient.buckets.append(bucket)
    _credit(bucket, meal_id, qty)


def _credit(bucket: _Bucket, meal_id: uuid.UUID, qty: Decimal) -> None:
    bucket.qty += qty.quantize(_MILLI, rounding=ROUND_CEILING)
    bucket.meals[meal_id] = None


def _stock(item: PantryItemOut | PantryItemIn | None, unit: str | None) -> Decimal | None:
    """Pantry stock in `unit`. None: held with no quantity, which covers any need. Stock in a
    unit that does not convert counts as zero, as the planner does."""
    if item is None:
        return _ZERO
    if item.quantity is None:
        return None
    if not item.quantity or not item.unit or unit is None:
        return _ZERO
    try:
        return convert(item.quantity, item.unit, unit).quantize(_MILLI, rounding=ROUND_FLOOR)
    except UnitError:
        return _ZERO


def _resolve(
    ingredient: _Ingredient,
    catalog: Mapping[uuid.UUID, CatalogEntry],
    quotes: Mapping[uuid.UUID, PriceQuote],
    pantry: Mapping[uuid.UUID, PantryItemOut | PantryItemIn],
) -> list[GroceryLine]:
    entry = catalog.get(ingredient.id)
    name = entry.name if entry else ingredient.fallback_name
    category = aisle_of(entry.category if entry else None)
    staple = bool(entry and entry.is_staple)
    quote = quotes.get(ingredient.id)
    held = pantry.get(ingredient.id)
    lines: list[GroceryLine] = []

    for bucket in ingredient.buckets:
        if not bucket.meals:
            continue  # the purchase unit was reserved but no recipe used it
        have = _stock(held, bucket.unit)
        need = bucket.qty

        def make(
            qty: Decimal | None,
            cost: int | None,
            in_pantry: bool,
            *,
            packages: int = 0,
            leftover: Decimal = _ZERO,
            source: PriceSource | None = None,
            bucket: _Bucket = bucket,
            need: Decimal = need,
        ) -> GroceryLine:
            return GroceryLine(
                ingredient_id=ingredient.id,
                display_name=name,
                qty=qty,
                unit=bucket.unit,
                needed_qty=need,
                est_cost_cents=cost,
                category=category,
                in_pantry=in_pantry,
                used_by=tuple(bucket.meals),
                packages=packages,
                leftover_qty=leftover,
                price_source=source,
            )

        if (
            quote is not None
            and bucket.unit is not None
            and bucket.unit == ingredient.purchase_unit
        ):
            line = purchase_line(
                need_qty=need,
                need_unit=bucket.unit,
                have_qty=have,
                have_unit=bucket.unit,
                package_size=quote.package_size,
                package_unit=quote.package_unit,
                package_price_cents=quote.package_price_cents,
                is_staple=staple,
            )
            if line.packages:
                lines.append(
                    make(
                        line.packages * quote.package_size,
                        line.cost_cents,
                        False,
                        packages=line.packages,
                        leftover=line.waste_qty,
                        source=quote.source,
                    )
                )
            else:
                lines.append(make(need, 0, True, source=quote.source))
            continue

        # No price for this unit: list what has to be bought, unrounded and unpriced.
        buy = _ZERO if have is None else max(_ZERO, need - have)
        if staple or buy == 0:
            lines.append(make(need, 0, True))
        else:
            lines.append(make(buy, None, False))

    if not any(b.meals for b in ingredient.buckets) and ingredient.unquantified:
        covered = staple or (held is not None and (held.quantity is None or held.quantity > 0))
        lines.append(
            GroceryLine(
                ingredient_id=ingredient.id,
                display_name=name,
                qty=None,
                unit=None,
                needed_qty=None,
                est_cost_cents=0 if covered else None,
                category=category,
                in_pantry=covered,
                used_by=tuple(ingredient.unquantified),
            )
        )
    return lines


def _raw_line(raw: _Raw) -> GroceryLine:
    return GroceryLine(
        ingredient_id=None,
        display_name=raw.name,
        qty=raw.qty,
        unit=raw.unit,
        needed_qty=raw.qty,
        est_cost_cents=None,
        category=OTHER_AISLE,
        in_pantry=False,
        used_by=tuple(raw.meals),
    )
