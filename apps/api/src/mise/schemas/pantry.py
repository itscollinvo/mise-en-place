"""Pantry request and response schemas (SSD 3.2 pantry_items).

`quantity` is numeric(10,3): non-negative with at most 3 decimal places. Unlike recipes, extra
places are rejected rather than rounded. A null `quantity` means "have some". `is_staple` is a
catalog attribute of the ingredient (read-only here); pantry_items has no such column.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    StringConstraints,
    model_validator,
)

MAX_QTY = Decimal("9999999")
MAX_UNIT = 32
DEFAULT_LIMIT = 100
MAX_LIMIT = 200
_PLACES = Decimal("0.001")


def _check_places(qty: Decimal) -> Decimal:
    quantized = qty.quantize(_PLACES)
    if quantized != qty:
        raise ValueError("quantity allows at most 3 decimal places")
    return quantized


Quantity = Annotated[
    Decimal,
    Field(ge=0, le=MAX_QTY, allow_inf_nan=False),
    AfterValidator(_check_places),
    # JSON numbers on the wire; Decimal stays the in-process type.
    PlainSerializer(float, return_type=float, when_used="json"),
]
Unit = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_UNIT)]


class PantryItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ingredient_id: uuid.UUID
    quantity: Quantity | None = None
    unit: Unit | None = None


class PantryItemPatch(BaseModel):
    """Only sent fields change; null clears. An empty body is a 422."""

    model_config = ConfigDict(extra="forbid")

    quantity: Quantity | None = None
    unit: Unit | None = None

    @model_validator(mode="after")
    def _non_empty(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("send at least one of quantity, unit")
        return self


class PantryItemOut(BaseModel):
    id: uuid.UUID
    ingredient_id: uuid.UUID
    name: str
    is_staple: bool
    quantity: Quantity | None
    unit: str | None
    updated_at: datetime


class PantryList(BaseModel):
    items: list[PantryItemOut]
    next_cursor: str | None
