"""Recipe request and response schemas (SSD sections 3 and 7).

Quantities are numeric(10,3) in the database: non-negative, at most 3 decimal places (extra
places are rounded half up). Units are free text stored as given (the column is `text`);
COMMON_UNITS is what the editor suggests, not a constraint.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    StringConstraints,
    model_validator,
)

from mise.recipes.scale import quantize_qty

COMMON_UNITS = (
    "tsp", "tbsp", "cup", "fl oz", "pint", "quart", "gallon", "ml", "l",
    "oz", "lb", "g", "kg", "each", "clove", "bunch", "can", "pinch", "slice", "package",
)  # fmt: skip

MIN_SERVINGS = 1
MAX_SERVINGS = 24
MAX_QTY = Decimal("9999999")  # numeric(10,3): rounding up to 3 places must still fit

SourceType = Literal["video", "url", "manual", "ai"]
Platform = Literal["tiktok", "instagram", "facebook", "youtube", "web", "other"]
MatchStatus = Literal["matched", "unmatched"]

Servings = Annotated[int, Field(ge=MIN_SERVINGS, le=MAX_SERVINGS)]
Tag = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]


def _dedupe[T](items: list[T]) -> list[T]:
    return list(dict.fromkeys(items))


Qty = Annotated[
    Decimal,
    Field(ge=0, le=MAX_QTY, allow_inf_nan=False),
    AfterValidator(quantize_qty),
    # JSON numbers on the wire; Decimal stays the in-process type.
    PlainSerializer(float, return_type=float, when_used="json"),
]


class IngredientIn(BaseModel):
    # Only meaningful on PATCH: the id of an existing row of this recipe. When the raw text is
    # unchanged the earlier canonical match is kept instead of being recomputed.
    id: uuid.UUID | None = None
    raw_text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    qty: Qty | None = None
    unit: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)] | None
    ) = None
    prep_note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] | None = (
        None
    )
    optional: bool = False


class StepIn(BaseModel):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    timer_seconds: int | None = Field(default=None, ge=0, le=86_400)


class RecipeFields(BaseModel):
    """Scalar fields shared by create (required title) and patch (all optional)."""

    servings: Servings | None = None
    cuisine: Annotated[str, StringConstraints(strip_whitespace=True, max_length=50)] | None = None
    flavor_tags: Annotated[list[Tag], AfterValidator(_dedupe)] = Field(
        default_factory=list, max_length=20
    )
    texture_tags: Annotated[list[Tag], AfterValidator(_dedupe)] = Field(
        default_factory=list, max_length=20
    )
    cook_minutes: int | None = Field(default=None, ge=0, le=1440)
    yields_leftovers: bool = False
    leftover_servings: Servings | None = None
    leftover_base_tag: Tag | None = None
    consumes_leftover_tag: Tag | None = None
    notes: Annotated[str, StringConstraints(strip_whitespace=True, max_length=5000)] | None = None


class RecipeCreate(RecipeFields):
    """POST body. Manual recipes only: source_type is always 'manual' and the owner is the token."""

    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    ingredients: list[IngredientIn] = Field(min_length=1, max_length=100)
    steps: list[StepIn] = Field(min_length=1, max_length=100)


class RecipePatch(BaseModel):
    """PATCH body. Only the fields sent are changed. A list sent replaces the whole list."""

    title: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
        | None
    ) = None
    servings: Servings | None = None
    cuisine: Annotated[str, StringConstraints(strip_whitespace=True, max_length=50)] | None = None
    flavor_tags: Annotated[list[Tag], AfterValidator(_dedupe)] | None = Field(
        default=None, max_length=20
    )
    texture_tags: Annotated[list[Tag], AfterValidator(_dedupe)] | None = Field(
        default=None, max_length=20
    )
    cook_minutes: int | None = Field(default=None, ge=0, le=1440)
    yields_leftovers: bool | None = None
    leftover_servings: Servings | None = None
    leftover_base_tag: Tag | None = None
    consumes_leftover_tag: Tag | None = None
    notes: Annotated[str, StringConstraints(strip_whitespace=True, max_length=5000)] | None = None
    ingredients: list[IngredientIn] | None = Field(default=None, min_length=1, max_length=100)
    steps: list[StepIn] | None = Field(default=None, min_length=1, max_length=100)

    @model_validator(mode="after")
    def _not_null(self) -> Self:
        # Optional columns may be cleared with an explicit null; these may not.
        for name in ("title", "flavor_tags", "texture_tags", "yields_leftovers"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        for name in ("ingredients", "steps"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


class IngredientOut(BaseModel):
    id: uuid.UUID
    position: int | None
    raw_text: str | None
    qty: Qty | None
    unit: str | None
    prep_note: str | None
    optional: bool
    # The canonical catalog row this line was matched to; null when unmatched (raw_text kept).
    ingredient_id: uuid.UUID | None
    canonical_name: str | None
    match_status: MatchStatus


class StepOut(BaseModel):
    id: uuid.UUID
    position: int | None
    text: str
    timer_seconds: int | None


class RecipeSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    source_type: SourceType
    servings: int | None
    cuisine: str | None
    cook_minutes: int | None
    image_path: str | None
    created_at: datetime
    updated_at: datetime


class RecipeList(BaseModel):
    items: list[RecipeSummary]
    next_cursor: str | None


class RecipeOut(BaseModel):
    id: uuid.UUID
    title: str
    source_type: SourceType
    source_url: str | None
    platform: Platform | None
    author_handle: str | None
    # The stored servings, or the requested target when `?servings=` scaled the quantities.
    servings: int | None
    scaled_from_servings: int | None = None
    cuisine: str | None
    flavor_tags: list[str]
    texture_tags: list[str]
    cook_minutes: int | None
    yields_leftovers: bool
    leftover_servings: int | None
    leftover_base_tag: str | None
    consumes_leftover_tag: str | None
    image_path: str | None
    extraction_confidence: float | None
    notes: str | None
    est_cost_cents: int | None
    created_at: datetime
    updated_at: datetime
    ingredients: list[IngredientOut]
    steps: list[StepOut]
