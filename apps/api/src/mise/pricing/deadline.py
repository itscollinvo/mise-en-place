"""A price provider that gives up when the plan job is running out of time.

The plan job has a fixed time budget. Pricing is the one step that can still ask the model for
many batches, so each batch must fit in the time the job can spare. Ingredients that are not
priced in time stay unpriced and recipes that need them drop out of the plan.
"""

import asyncio
from collections.abc import Awaitable, Callable

from mise.pricing.provider import IngredientInfo, PriceProvider, PriceQuote

MIN_BATCH_SECONDS = 20.0
MAX_BATCH_SECONDS = 45.0


class DeadlinePriceProvider:
    def __init__(
        self,
        inner: PriceProvider,
        slack: Callable[[], float],
        *,
        min_seconds: float = MIN_BATCH_SECONDS,
        max_seconds: float = MAX_BATCH_SECONDS,
        before: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        """`slack()` is how many seconds the job can still spend on pricing; `before` runs
        just before each model call."""
        self._inner = inner
        self._slack = slack
        self._min = min_seconds
        self._max = max_seconds
        self._before = before

    async def quote(self, ingredients: list[IngredientInfo], zip3: str) -> list[PriceQuote]:
        slack = self._slack()
        if slack < self._min:
            return []
        if self._before is not None:
            await self._before()  # e.g. end the database transaction before the model call
        try:
            return await asyncio.wait_for(
                self._inner.quote(ingredients, zip3), min(self._max, slack)
            )
        except TimeoutError:
            return []
