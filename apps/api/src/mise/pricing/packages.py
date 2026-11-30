"""Package-size rounding (SSD 5.3): the cost of a plan is what you would buy, in whole packages.

Pure functions. Quantities are Decimal, money is integer cents. Units convert only within one
dimension (mass, volume, or a count-like unit); mixing dimensions raises UnitError. Converting
mass to volume needs a per-ingredient density, which is out of scope here.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal

STAPLES_ALLOWANCE_CENTS = 300  # $3 per week, added once per plan (SSD 5.3)


class UnitError(ValueError):
    """Unknown unit, or two units that cannot be converted into each other."""


# unit -> (dimension, size in the dimension's base unit). Base units: g, ml, each.
_UNITS: dict[str, tuple[str, Decimal]] = {
    "g": ("mass", Decimal(1)),
    "kg": ("mass", Decimal(1000)),
    "oz": ("mass", Decimal("28.349523125")),
    "lb": ("mass", Decimal("453.59237")),
    "ml": ("volume", Decimal(1)),
    "l": ("volume", Decimal(1000)),
    "tsp": ("volume", Decimal("4.92892159375")),
    "tbsp": ("volume", Decimal("14.78676478125")),
    "fl oz": ("volume", Decimal("29.5735295625")),
    "cup": ("volume", Decimal("236.5882365")),
    "pint": ("volume", Decimal("473.176473")),
    "quart": ("volume", Decimal("946.352946")),
    "gal": ("volume", Decimal("3785.411784")),
    "each": ("count", Decimal(1)),
    "dozen": ("count", Decimal(12)),
    # Natural units are their own dimension: a bunch is not a head is not an each.
    "bunch": ("bunch", Decimal(1)),
    "head": ("head", Decimal(1)),
    "can": ("can", Decimal(1)),
    "clove": ("clove", Decimal(1)),
    "stick": ("stick", Decimal(1)),
    "package": ("package", Decimal(1)),
}

_ALIASES = {
    "gram": "g", "grams": "g", "kilogram": "kg", "kilograms": "kg",
    "ounce": "oz", "ounces": "oz", "pound": "lb", "pounds": "lb", "lbs": "lb",
    "milliliter": "ml", "milliliters": "ml", "millilitre": "ml", "liter": "l",
    "liters": "l", "litre": "l", "litres": "l", "teaspoon": "tsp", "teaspoons": "tsp",
    "tablespoon": "tbsp", "tablespoons": "tbsp", "fluid ounce": "fl oz",
    "fluid ounces": "fl oz", "fl. oz": "fl oz", "floz": "fl oz", "cups": "cup",
    "pints": "pint", "pt": "pint", "quarts": "quart", "qt": "quart", "gallon": "gal",
    "gallons": "gal", "ea": "each", "count": "each", "piece": "each", "pieces": "each",
    "dozens": "dozen", "bunches": "bunch", "heads": "head", "cans": "can",
    "cloves": "clove", "sticks": "stick", "packages": "package", "pkg": "package",
}  # fmt: skip


def normalize_unit(unit: str) -> str:
    key = " ".join(unit.strip().lower().split())
    key = _ALIASES.get(key, key)
    if key not in _UNITS:
        raise UnitError(f"unknown unit: {unit!r}")
    return key


def convert(qty: Decimal, from_unit: str, to_unit: str) -> Decimal:
    """Convert qty between two units of the same dimension."""
    src, dst = normalize_unit(from_unit), normalize_unit(to_unit)
    src_dim, src_factor = _UNITS[src]
    dst_dim, dst_factor = _UNITS[dst]
    if src_dim != dst_dim:
        raise UnitError(f"cannot convert {src} ({src_dim}) to {dst} ({dst_dim})")
    if src == dst:
        return qty
    return qty * src_factor / dst_factor


@dataclass(frozen=True)
class PurchaseLine:
    """What to buy for one ingredient. Quantities are in the package unit."""

    packages: int
    cost_cents: int
    buy_qty: Decimal  # shortfall after pantry, before rounding up to packages
    waste_qty: Decimal  # leftover after the week: packages * size - buy_qty


def purchase_line(
    *,
    need_qty: Decimal,
    need_unit: str,
    have_qty: Decimal | None,
    have_unit: str | None,
    package_size: Decimal,
    package_unit: str,
    package_price_cents: int,
    is_staple: bool = False,
) -> PurchaseLine:
    """Whole packages to buy and their cost.

    have_qty=None means the pantry holds the ingredient with no quantity, which covers the need
    fully. Pass Decimal(0) when the pantry has none. Staples cost nothing here: they are
    amortized into the weekly allowance added by plan_cost.
    """
    if need_qty < 0 or (have_qty is not None and have_qty < 0):
        raise ValueError("quantities must not be negative")
    if package_size <= 0:
        raise ValueError("package_size must be positive")
    if package_price_cents < 0:
        raise ValueError("package_price_cents must not be negative")

    need = convert(need_qty, need_unit, package_unit)
    if have_qty is None:
        have = need
    elif have_qty == 0:
        have = Decimal(0)
    else:
        if have_unit is None:
            raise UnitError("have_unit is required when have_qty is set")
        have = convert(have_qty, have_unit, package_unit)

    buy = max(Decimal(0), need - have)
    if is_staple or buy == 0:
        return PurchaseLine(0, 0, buy, Decimal(0))
    packages = int((buy / package_size).to_integral_value(rounding=ROUND_CEILING))
    return PurchaseLine(
        packages=packages,
        cost_cents=packages * package_price_cents,
        buy_qty=buy,
        waste_qty=packages * package_size - buy,
    )


def plan_cost(
    lines: Iterable[PurchaseLine], staples_allowance_cents: int = STAPLES_ALLOWANCE_CENTS
) -> int:
    """Sum of line costs plus the weekly staples allowance."""
    return sum(line.cost_cents for line in lines) + staples_allowance_cents
