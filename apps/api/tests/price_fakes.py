"""In-memory stand-ins for the price repo and providers. No database, no network."""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal

from mise.db.prices import EstimateRow, OverrideRow
from mise.pricing.provider import IngredientInfo, PriceQuote

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
USER = uuid.UUID("11111111-1111-1111-1111-111111111111")
OTHER = uuid.UUID("22222222-2222-2222-2222-222222222222")


def ing(n: int, name: str | None = None, **kw: object) -> IngredientInfo:
    return IngredientInfo(
        id=uuid.UUID(int=n),
        name=name or f"ingredient {n}",
        package_size=kw.get("package_size", Decimal(16)),  # type: ignore[arg-type]
        package_unit=kw.get("package_unit", "oz"),  # type: ignore[arg-type]
        is_staple=bool(kw.get("is_staple", False)),
    )


class FakePriceRepo:
    def __init__(self, ingredients: Sequence[IngredientInfo] = ()) -> None:
        self.ingredients = {i.id: i for i in ingredients}
        self.overrides: dict[tuple[uuid.UUID, uuid.UUID], OverrideRow] = {}
        self.estimates: list[EstimateRow] = []
        self.saved: list[tuple[str, list[PriceQuote]]] = []

    async def get_ingredients(self, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, IngredientInfo]:
        return {i: self.ingredients[i] for i in ids if i in self.ingredients}

    async def get_overrides(
        self, user_id: uuid.UUID, ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, OverrideRow]:
        return {i: self.overrides[user_id, i] for i in ids if (user_id, i) in self.overrides}

    async def set_override(
        self,
        user_id: uuid.UUID,
        ingredient_id: uuid.UUID,
        package_price_cents: int,
        package_size: Decimal | None,
        package_unit: str | None,
        store_label: str | None,
    ) -> OverrideRow:
        row = OverrideRow(
            ingredient_id, package_price_cents, package_size, package_unit, store_label, NOW
        )
        self.overrides[user_id, ingredient_id] = row
        return row

    async def delete_override(self, user_id: uuid.UUID, ingredient_id: uuid.UUID) -> None:
        self.overrides.pop((user_id, ingredient_id), None)

    async def get_estimates(
        self, regions: Sequence[str], ids: Sequence[uuid.UUID], now: datetime
    ) -> list[EstimateRow]:
        return [
            r
            for r in self.estimates
            if r.region in regions
            and r.ingredient_id in ids
            and (r.expires_at is None or r.expires_at > now)
        ]

    async def save_estimates(self, region: str, quotes: Sequence[PriceQuote]) -> None:
        self.saved.append((region, list(quotes)))
        for q in quotes:
            self.estimates.append(
                EstimateRow(
                    q.ingredient_id,
                    region,
                    q.package_unit,
                    q.package_price_cents,
                    q.confidence,
                    q.expires_at,
                )
            )


class FakeProvider:
    """Prices every ingredient at 100 cents and records each call."""

    def __init__(self, cents: int = 100) -> None:
        self.cents = cents
        self.calls: list[list[IngredientInfo]] = []

    async def quote(self, ingredients: list[IngredientInfo], zip3: str) -> list[PriceQuote]:
        self.calls.append(list(ingredients))
        return [
            PriceQuote(
                ingredient_id=i.id,
                package_price_cents=self.cents,
                package_size=i.package_size or Decimal(1),
                package_unit=i.package_unit or "each",
                source="llm",
                confidence=0.3,
                expires_at=NOW,
            )
            for i in ingredients
        ]
