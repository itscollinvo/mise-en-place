"""Aisle grouping: the ingredient_category enum in a store-walk order. Pure."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Protocol

# Roughly the order a shopper walks a US supermarket: fresh first, frozen last-but-one so it
# stays cold, then the center aisles. Every ingredient_category value must appear here.
AISLE_ORDER: tuple[str, ...] = (
    "produce",
    "meat_seafood",
    "dairy_eggs",
    "bakery",
    "pantry_dry",
    "canned_jarred",
    "condiments",
    "spices",
    "beverages",
    "frozen",
    "other",
)
OTHER_AISLE = "other"

AISLE_LABELS: dict[str, str] = {
    "produce": "Produce",
    "meat_seafood": "Meat & seafood",
    "dairy_eggs": "Dairy & eggs",
    "bakery": "Bakery",
    "pantry_dry": "Dry goods",
    "canned_jarred": "Canned & jarred",
    "condiments": "Condiments & oils",
    "spices": "Spices",
    "beverages": "Beverages",
    "frozen": "Frozen",
    "other": "Other",
}

_RANK = {aisle: rank for rank, aisle in enumerate(AISLE_ORDER)}


def aisle_of(category: str | None) -> str:
    """The aisle a category belongs to; unknown or missing categories land in `other`."""
    return category if category in _RANK else OTHER_AISLE


def aisle_label(category: str | None) -> str:
    return AISLE_LABELS[aisle_of(category)]


def aisle_rank(category: str | None) -> int:
    return _RANK[aisle_of(category)]


class _Aisled(Protocol):
    @property
    def category(self) -> str | None: ...

    @property
    def est_cost_cents(self) -> int | None: ...


@dataclass(frozen=True)
class AisleGroup[T: _Aisled]:
    category: str
    items: tuple[T, ...]
    subtotal_cents: int  # unpriced items count as 0


def group_by_aisle[T: _Aisled](items: Iterable[T]) -> list[AisleGroup[T]]:
    """Items grouped by aisle in walk order, keeping the given order inside each group. Aisles
    with no items are left out."""
    buckets: dict[str, list[T]] = {}
    for item in items:
        buckets.setdefault(aisle_of(item.category), []).append(item)
    return [
        AisleGroup(aisle, tuple(buckets[aisle]), _subtotal(buckets[aisle]))
        for aisle in AISLE_ORDER
        if aisle in buckets
    ]


def _subtotal(items: Sequence[_Aisled]) -> int:
    return sum(item.est_cost_cents or 0 for item in items)
