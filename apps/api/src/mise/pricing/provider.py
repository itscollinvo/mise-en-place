"""Provider-agnostic pricing types (SSD 5.1). A Phase 2 Kroger provider uses the same Protocol."""

import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal, Protocol

from pydantic import BaseModel

PriceSource = Literal["user", "llm", "seed"]


@dataclass(frozen=True)
class IngredientInfo:
    """What a provider needs to know about a canonical ingredient."""

    id: uuid.UUID
    name: str
    package_size: Decimal | None
    package_unit: str | None
    is_staple: bool = False


class PriceQuote(BaseModel):
    """The price of one package of an ingredient. Money is integer cents."""

    ingredient_id: uuid.UUID
    package_price_cents: int
    package_size: Decimal
    package_unit: str
    source: PriceSource
    confidence: float
    expires_at: datetime | None = None


class PriceProvider(Protocol):
    """Quotes packages for ingredients in a region (the first three digits of a ZIP).

    A provider returns a quote only for ingredients it can price; missing ones are omitted.
    """

    async def quote(self, ingredients: list[IngredientInfo], zip3: str) -> list[PriceQuote]: ...


class NoProvider:
    """A provider that never quotes. A PriceService built on it answers from user overrides, the
    regional cache and the national seed only: it makes no model call and saves nothing."""

    async def quote(self, ingredients: list[IngredientInfo], zip3: str) -> list[PriceQuote]:
        return []
