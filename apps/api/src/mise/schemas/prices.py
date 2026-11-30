"""Price request and response schemas (SSD 5). Money is integer cents."""

import uuid
from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, Field, model_validator

from mise.pricing.packages import UnitError, normalize_unit


class PriceQuoteOut(BaseModel):
    ingredient_id: uuid.UUID
    package_price_cents: int
    package_size: float
    package_unit: str
    source: Literal["user", "llm", "seed"]
    confidence: float
    expires_at: datetime | None


class PricesOut(BaseModel):
    zip3: str
    # Ingredients nobody could price are omitted.
    quotes: list[PriceQuoteOut]


class PriceOverrideIn(BaseModel):
    package_price_cents: int = Field(gt=0, le=1_000_000)
    # Optional custom package. Both or neither; otherwise the catalog package applies.
    package_size: float | None = Field(default=None, gt=0, le=100_000)
    package_unit: str | None = Field(default=None, max_length=20)
    store_label: str | None = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def _size_and_unit_together(self) -> Self:
        if (self.package_size is None) != (self.package_unit is None):
            raise ValueError("package_size and package_unit must be set together")
        if self.package_unit is not None:
            try:
                self.package_unit = normalize_unit(self.package_unit)
            except UnitError as exc:
                raise ValueError(str(exc)) from None
        return self


class PriceOverrideOut(BaseModel):
    ingredient_id: uuid.UUID
    package_price_cents: int
    package_size: float | None
    package_unit: str | None
    store_label: str | None
    updated_at: datetime
