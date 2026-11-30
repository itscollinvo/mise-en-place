"""Price resolution (SSD 5.1).

Order per ingredient: user override -> unexpired regional cache (price_estimates for the zip3)
-> national seed (price_estimates region '000') -> provider (LLM in the MVP; its answers are
written back to the regional cache for 30 days). Kroger slots in ahead of the cache in Phase 2.
Ingredients nobody can price are omitted from the result.
"""

import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from decimal import Decimal

from mise.db.prices import EstimateRow, OverrideRow, PriceRepo
from mise.llm.errors import LLMError
from mise.llm.schemas import PRICE_BATCH_SIZE
from mise.log import get_logger
from mise.pricing.provider import IngredientInfo, PriceProvider, PriceQuote

log = get_logger("mise.pricing")

NATIONAL_REGION = "000"


class UnknownIngredientError(LookupError):
    def __init__(self, ids: Sequence[uuid.UUID]) -> None:
        super().__init__(f"unknown ingredient ids: {', '.join(str(i) for i in ids)}")
        self.ids = list(ids)


class PriceService:
    def __init__(
        self,
        repo: PriceRepo,
        provider: PriceProvider,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._repo = repo
        self._provider = provider
        self._clock = clock

    async def quote(
        self, user_id: uuid.UUID, ingredient_ids: Sequence[uuid.UUID], zip3: str
    ) -> list[PriceQuote]:
        """Quotes in request order. Raises UnknownIngredientError for ids not in the catalog."""
        ids = list(dict.fromkeys(ingredient_ids))
        infos = await self._repo.get_ingredients(ids)
        unknown = [i for i in ids if i not in infos]
        if unknown:
            raise UnknownIngredientError(unknown)

        found: dict[uuid.UUID, PriceQuote] = {}

        overrides = await self._repo.get_overrides(user_id, ids)
        for iid, ov in overrides.items():
            q = _override_quote(infos[iid], ov)
            if q is not None:
                found[iid] = q

        rest = [i for i in ids if i not in found]
        if rest:
            now = self._clock()
            rows = await self._repo.get_estimates([zip3, NATIONAL_REGION], rest, now)
            for iid, q in _estimate_quotes(infos, rows).items():
                found[iid] = q

        missing = [infos[i] for i in ids if i not in found]
        if missing:
            for q in await self._ask_provider(missing, zip3):
                found[q.ingredient_id] = q

        return [found[i] for i in ids if i in found]

    async def _ask_provider(self, missing: list[IngredientInfo], zip3: str) -> list[PriceQuote]:
        out: list[PriceQuote] = []
        for start in range(0, len(missing), PRICE_BATCH_SIZE):
            batch = missing[start : start + PRICE_BATCH_SIZE]
            try:
                quotes = await self._provider.quote(batch, zip3)
            except LLMError as exc:
                # Budget, timeout, bad output: price what we can and leave these unpriced.
                log.warning("price_provider_failed", error_type=type(exc).__name__)
                continue
            if quotes:
                await self._repo.save_estimates(zip3, quotes)
                out.extend(quotes)
        return out

    async def set_override(
        self,
        user_id: uuid.UUID,
        ingredient_id: uuid.UUID,
        package_price_cents: int,
        package_size: Decimal | None,
        package_unit: str | None,
        store_label: str | None,
    ) -> OverrideRow:
        await self._require_ingredient(ingredient_id)
        return await self._repo.set_override(
            user_id, ingredient_id, package_price_cents, package_size, package_unit, store_label
        )

    async def delete_override(self, user_id: uuid.UUID, ingredient_id: uuid.UUID) -> None:
        await self._require_ingredient(ingredient_id)
        await self._repo.delete_override(user_id, ingredient_id)

    async def _require_ingredient(self, ingredient_id: uuid.UUID) -> None:
        if ingredient_id not in await self._repo.get_ingredients([ingredient_id]):
            raise UnknownIngredientError([ingredient_id])


def _override_quote(info: IngredientInfo, ov: OverrideRow) -> PriceQuote | None:
    # The override's size and unit travel together; otherwise use the catalog package.
    size = info.package_size
    unit = info.package_unit
    if ov.package_size and ov.package_unit:
        size, unit = ov.package_size, ov.package_unit
    if not size or not unit:
        return None
    return PriceQuote(
        ingredient_id=info.id,
        package_price_cents=ov.package_price_cents,
        package_size=size,
        package_unit=unit,
        source="user",
        confidence=1.0,
        expires_at=None,
    )


def _estimate_quotes(
    infos: dict[uuid.UUID, IngredientInfo], rows: list[EstimateRow]
) -> dict[uuid.UUID, PriceQuote]:
    """Regional cache beats the national seed row; the seed row is never overwritten."""
    best: dict[uuid.UUID, EstimateRow] = {}
    for r in rows:
        cur = best.get(r.ingredient_id)
        if cur is None or (cur.region == NATIONAL_REGION and r.region != NATIONAL_REGION):
            best[r.ingredient_id] = r
    out: dict[uuid.UUID, PriceQuote] = {}
    for iid, r in best.items():
        info = infos[iid]
        if not info.package_size or not info.package_unit:
            continue
        seed = r.region == NATIONAL_REGION
        out[iid] = PriceQuote(
            ingredient_id=iid,
            package_price_cents=r.package_price_cents,
            package_size=info.package_size,
            package_unit=info.package_unit,
            source="seed" if seed else "llm",
            confidence=r.confidence if r.confidence is not None else 0.4,
            expires_at=r.expires_at,
        )
    return out
