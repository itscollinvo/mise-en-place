"""Prepare recipe and pantry quantities in integer package milli-units."""

import uuid
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from mise.pricing.packages import UnitError, convert
from mise.pricing.provider import IngredientInfo, PriceQuote
from mise.recipes.scale import scale_qty
from mise.schemas.pantry import PantryItemIn, PantryItemOut
from mise.schemas.recipes import RecipeOut

MILLI = 1000


@dataclass(frozen=True)
class Supply:
    unit: str | None
    size: int
    price_cents: int
    staple: bool
    pantry: int | None  # None is an unquantified pantry entry covering the full need.


def supplies_for(
    catalog: Mapping[uuid.UUID, IngredientInfo],
    quotes: Mapping[uuid.UUID, PriceQuote],
    pantry: Mapping[uuid.UUID, PantryItemIn | PantryItemOut],
) -> dict[uuid.UUID, Supply]:
    supplies: dict[uuid.UUID, Supply] = {}
    for iid in catalog.keys() | quotes.keys() | pantry.keys():
        info, quote, item = catalog.get(iid), quotes.get(iid), pantry.get(iid)
        unit = (
            quote.package_unit
            if quote is not None
            else (
                (info.package_unit if info is not None else None)
                or (item.unit if item is not None else None)
            )
        )
        size = 0
        if quote is not None:
            size = int((quote.package_size * MILLI).to_integral_value(rounding=ROUND_FLOOR))
            if size <= 0 or quote.package_price_cents < 0:
                raise ValueError(f"invalid package quote for ingredient {iid}")
        have: int | None = 0
        if item is not None:
            if item.quantity is None:
                have = None
            elif item.quantity and item.unit and unit:
                try:
                    qty = convert(item.quantity, item.unit, unit)
                    have = int((qty * MILLI).to_integral_value(rounding=ROUND_FLOOR))
                except UnitError:
                    # Free-text pantry units sometimes cannot be converted. Credit zero stock.
                    pass
        supplies[iid] = Supply(
            unit,
            size,
            quote.package_price_cents if quote else 0,
            bool(info and info.is_staple),
            have,
        )
    return supplies


class UnpricedRecipe(ValueError):
    """A required ingredient or serving size could not be represented in the budget."""


def recipe_quantities(
    recipe: RecipeOut, servings: int, supplies: Mapping[uuid.UUID, Supply]
) -> dict[uuid.UUID, int]:
    if recipe.servings is None:
        raise UnpricedRecipe("missing base servings")
    quantities: dict[uuid.UUID, Decimal] = defaultdict(Decimal)
    for line in recipe.ingredients:
        if line.optional or line.qty == 0:
            continue
        iid = line.ingredient_id
        if iid is None or iid not in supplies:
            raise UnpricedRecipe("required ingredient has no pricing or pantry data")
        supply = supplies[iid]
        if not supply.staple and supply.pantry == 0 and not supply.size:
            raise UnpricedRecipe("required ingredient has no price or usable pantry stock")
        try:
            qty = scale_qty(line.qty, recipe.servings, servings)
            if qty is not None and line.unit and supply.unit:
                quantities[iid] += convert(qty, line.unit, supply.unit)
                continue
        except UnitError:
            pass
        if not supply.staple and supply.pantry is not None:
            raise UnpricedRecipe("required ingredient quantity cannot be converted")

    # Round each meal's converted demand up and stock/capacity down to preserve budget safety.
    return {
        iid: int((qty * MILLI).to_integral_value(rounding=ROUND_CEILING))
        for iid, qty in quantities.items()
        if qty
    }
