"""LLM price estimates (SSD 5.2). The 3B model knows little about prices, so every result is marked
low confidence and obviously wrong values are dropped. Seeded prices always rank above these.

The only path to the model is `mise.llm` (`price_ingredients_call`). The `price_ingredients` schema
in `mise.llm.schemas` is used unchanged: answers are matched back to ingredients by name.
"""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from mise.llm.calls import price_ingredients_call
from mise.llm.client import LLMClient
from mise.llm.schemas import PRICE_BATCH_SIZE
from mise.log import get_logger
from mise.pricing.provider import IngredientInfo, PriceQuote

log = get_logger("mise.pricing")

LLM_PRICE_TTL = timedelta(days=30)
# One package above $100 is never a supermarket staple price; the model is hallucinating.
MAX_PACKAGE_PRICE_CENTS = 10_000
# Reported confidence is capped: these are estimates from a small model.
LLM_CONFIDENCE_CAP = 0.4


def _key(name: str) -> str:
    return " ".join(name.casefold().split())


def build_request(ingredients: list[IngredientInfo], zip3: str, now: datetime) -> str:
    lines = [
        f"Region: US ZIP prefix {zip3}. Date: {now:%B %Y}.",
        "Give the typical mid-tier US supermarket price in cents for ONE package of each item "
        "below, in that region. Use regular shelf prices, not sale or premium prices. "
        "Reply with one entry per item, with the name exactly as written, and your confidence "
        "from 0 to 1.",
        "Items:",
    ]
    for ing in ingredients:
        assert ing.package_size is not None and ing.package_unit is not None
        size = format(ing.package_size.normalize(), "f")
        lines.append(f"- {ing.name} ({size} {ing.package_unit})")
    return "\n".join(lines)


class LLMPriceProvider:
    def __init__(
        self,
        client: LLMClient,
        user_id: uuid.UUID,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._client = client
        self._user_id = user_id
        self._clock = clock

    async def quote(self, ingredients: list[IngredientInfo], zip3: str) -> list[PriceQuote]:
        """One model call for up to PRICE_BATCH_SIZE ingredients (the service does the batching).

        Ingredients without a catalog package size cannot be priced and are skipped. LLM errors
        propagate to the caller.
        """
        priceable = [i for i in ingredients if i.package_size and i.package_unit]
        if not priceable:
            return []
        if len(priceable) > PRICE_BATCH_SIZE:
            raise ValueError(f"at most {PRICE_BATCH_SIZE} ingredients per LLM call")
        now = self._clock()
        result = await price_ingredients_call(
            self._client, self._user_id, build_request(priceable, zip3, now)
        )
        by_name = {_key(i.name): i for i in priceable}
        quotes: dict[uuid.UUID, PriceQuote] = {}
        for entry in result.data.get("prices", []):
            ing = by_name.get(_key(str(entry.get("name", ""))))
            if ing is None or ing.id in quotes:
                continue
            quote = _to_quote(ing, entry, now)
            if quote is None:
                log.info("llm_price_dropped", reason="out_of_range")
                continue
            quotes[ing.id] = quote
        return list(quotes.values())


def _to_quote(ing: IngredientInfo, entry: dict[str, Any], now: datetime) -> PriceQuote | None:
    price = entry.get("package_price_cents")
    if isinstance(price, bool) or not isinstance(price, int):
        return None
    if price <= 0 or price > MAX_PACKAGE_PRICE_CENTS:
        return None
    raw_conf = entry.get("confidence")
    conf = float(raw_conf) if isinstance(raw_conf, int | float) else 0.0
    assert ing.package_size is not None and ing.package_unit is not None
    return PriceQuote(
        ingredient_id=ing.id,
        package_price_cents=price,
        package_size=ing.package_size,
        package_unit=ing.package_unit,
        source="llm",
        confidence=min(max(conf, 0.0), LLM_CONFIDENCE_CAP),
        expires_at=now + LLM_PRICE_TTL,
    )
