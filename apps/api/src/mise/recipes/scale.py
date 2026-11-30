"""Servings scaling. Pure functions, Decimal math only (no floats).

Quantities are stored as numeric(10,3), so results are rounded half-up to 3 decimal places. The
client turns them into fractions for display. A missing quantity ("salt to taste") stays missing.
"""

from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal

QTY_PLACES = Decimal("0.001")
MAX_SERVINGS = 24


class ScaleError(ValueError):
    """Raised for servings that cannot be used for scaling."""


def _check_servings(value: int, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ScaleError(f"{name} must be a positive integer")


def quantize_qty(qty: Decimal) -> Decimal:
    """Round to the stored precision (3 decimal places, half up)."""
    return qty.quantize(QTY_PLACES, rounding=ROUND_HALF_UP)


def scale_qty(qty: Decimal | None, from_servings: int, to_servings: int) -> Decimal | None:
    """Scale one quantity from `from_servings` to `to_servings`.

    Multiplies before dividing so the only rounding happens once, at the end.
    """
    _check_servings(from_servings, "from_servings")
    _check_servings(to_servings, "to_servings")
    if qty is None:
        return None
    if qty < 0:
        raise ScaleError("qty must not be negative")
    return quantize_qty(qty * Decimal(to_servings) / Decimal(from_servings))


def scale_quantities(
    quantities: Sequence[Decimal | None], from_servings: int, to_servings: int
) -> list[Decimal | None]:
    return [scale_qty(q, from_servings, to_servings) for q in quantities]
