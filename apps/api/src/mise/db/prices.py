"""Price persistence. Override queries always filter on the caller's user_id (the API uses the
service role, so RLS does not apply). price_estimates is shared reference data with no owner."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Protocol

from fastapi import Depends
from sqlalchemy import delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from mise.db.models import Ingredient, PriceEstimate, UserPriceOverride
from mise.db.session import get_session
from mise.pricing.provider import IngredientInfo, PriceQuote


@dataclass(frozen=True)
class OverrideRow:
    ingredient_id: uuid.UUID
    package_price_cents: int
    package_size: Decimal | None
    package_unit: str | None
    store_label: str | None
    updated_at: datetime


@dataclass(frozen=True)
class EstimateRow:
    ingredient_id: uuid.UUID
    region: str
    unit: str | None
    package_price_cents: int
    confidence: float | None
    expires_at: datetime | None


class PriceRepo(Protocol):
    async def get_ingredients(
        self, ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, IngredientInfo]: ...

    async def get_overrides(
        self, user_id: uuid.UUID, ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, OverrideRow]: ...

    async def set_override(
        self,
        user_id: uuid.UUID,
        ingredient_id: uuid.UUID,
        package_price_cents: int,
        package_size: Decimal | None,
        package_unit: str | None,
        store_label: str | None,
    ) -> OverrideRow: ...

    async def delete_override(self, user_id: uuid.UUID, ingredient_id: uuid.UUID) -> None: ...

    async def get_estimates(
        self,
        regions: Sequence[str],
        ids: Sequence[uuid.UUID],
        now: datetime,
    ) -> list[EstimateRow]:
        """Unexpired, priced LLM-source rows for the given regions (zip3 and '000')."""
        ...

    async def save_estimates(self, region: str, quotes: Sequence[PriceQuote]) -> None: ...


class SqlPriceRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_ingredients(self, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, IngredientInfo]:
        if not ids:
            return {}
        rows = await self._session.scalars(select(Ingredient).where(Ingredient.id.in_(ids)))
        return {
            r.id: IngredientInfo(r.id, r.name, r.package_size, r.package_unit, bool(r.is_staple))
            for r in rows
        }

    async def get_overrides(
        self, user_id: uuid.UUID, ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, OverrideRow]:
        if not ids:
            return {}
        rows = await self._session.scalars(
            select(UserPriceOverride).where(
                UserPriceOverride.user_id == user_id, UserPriceOverride.ingredient_id.in_(ids)
            )
        )
        return {r.ingredient_id: _override_row(r) for r in rows}

    async def set_override(
        self,
        user_id: uuid.UUID,
        ingredient_id: uuid.UUID,
        package_price_cents: int,
        package_size: Decimal | None,
        package_unit: str | None,
        store_label: str | None,
    ) -> OverrideRow:
        values = {
            "package_price_cents": package_price_cents,
            "package_size": package_size,
            "package_unit": package_unit,
            "store_label": store_label,
        }
        stmt = (
            insert(UserPriceOverride)
            .values(user_id=user_id, ingredient_id=ingredient_id, **values)
            .on_conflict_do_update(
                index_elements=[UserPriceOverride.user_id, UserPriceOverride.ingredient_id],
                set_={**values, "updated_at": func.now()},
            )
            .returning(UserPriceOverride)
        )
        row = await self._session.scalar(stmt, execution_options={"populate_existing": True})
        assert row is not None
        return _override_row(row)

    async def delete_override(self, user_id: uuid.UUID, ingredient_id: uuid.UUID) -> None:
        await self._session.execute(
            delete(UserPriceOverride).where(
                UserPriceOverride.user_id == user_id,
                UserPriceOverride.ingredient_id == ingredient_id,
            )
        )

    async def get_estimates(
        self, regions: Sequence[str], ids: Sequence[uuid.UUID], now: datetime
    ) -> list[EstimateRow]:
        if not ids:
            return []
        rows = await self._session.scalars(
            select(PriceEstimate).where(
                PriceEstimate.ingredient_id.in_(ids),
                PriceEstimate.region.in_(list(regions)),
                PriceEstimate.source == "llm",
                PriceEstimate.package_price_cents.is_not(None),
                or_(PriceEstimate.expires_at.is_(None), PriceEstimate.expires_at > now),
            )
        )
        return [
            EstimateRow(
                r.ingredient_id,
                r.region,
                r.unit,
                r.package_price_cents,  # type: ignore[arg-type]  # filtered not null above
                r.confidence,
                r.expires_at,
            )
            for r in rows
        ]

    async def save_estimates(self, region: str, quotes: Sequence[PriceQuote]) -> None:
        for q in quotes:
            values = {
                "unit": q.package_unit,
                "package_price_cents": q.package_price_cents,
                "unit_price_cents": _unit_price_cents(q),
                "confidence": q.confidence,
                "expires_at": q.expires_at,
            }
            stmt = (
                insert(PriceEstimate)
                .values(ingredient_id=q.ingredient_id, region=region, source="llm", **values)
                .on_conflict_do_update(
                    index_elements=[
                        PriceEstimate.ingredient_id,
                        PriceEstimate.region,
                        PriceEstimate.source,
                    ],
                    set_={**values, "fetched_at": func.now()},
                )
            )
            await self._session.execute(stmt)


def _unit_price_cents(q: PriceQuote) -> int:
    return int((Decimal(q.package_price_cents) / q.package_size).to_integral_value())


def _override_row(r: UserPriceOverride) -> OverrideRow:
    return OverrideRow(
        r.ingredient_id,
        r.package_price_cents,
        r.package_size,
        r.package_unit,
        r.store_label,
        r.updated_at,
    )


def get_price_repo(session: Annotated[AsyncSession, Depends(get_session)]) -> PriceRepo:
    return SqlPriceRepo(session)
