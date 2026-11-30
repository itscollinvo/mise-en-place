"""Profile request and response schemas (SSD sections 3 and 7).

Money is integer cents. Allergies and diet are sensitive and must never be logged.
"""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

Diet = Literal["vegetarian", "pescatarian", "halal", "kosher", "gluten_free", "dairy_free"]
Allergen = Literal[
    "peanut", "tree_nut", "shellfish", "fish", "egg", "milk", "soy", "wheat", "sesame"
]
Cuisine = Literal[
    "american", "mexican", "italian", "french", "spanish", "greek", "mediterranean",
    "middle_eastern", "turkish", "moroccan", "ethiopian", "west_african", "indian",
    "pakistani", "thai", "vietnamese", "chinese", "japanese", "korean", "filipino",
    "indonesian", "malaysian", "caribbean", "brazilian", "peruvian", "cajun_creole",
    "german", "british", "eastern_european", "other",
]  # fmt: skip


def _dedupe[T](items: list[T]) -> list[T]:
    return list(dict.fromkeys(items))


Deduped = AfterValidator(_dedupe)


class CuisinePrefs(BaseModel):
    liked: Annotated[list[Cuisine], Deduped] = Field(default_factory=list)
    avoid: Annotated[list[Cuisine], Deduped] = Field(default_factory=list)


class ProfileIn(BaseModel):
    """PUT body. A user id in the body is ignored; the id always comes from the token."""

    display_name: str | None = Field(default=None, max_length=100)
    household_size: int = Field(default=2, ge=1, le=12)
    zip: str | None = Field(default=None, pattern=r"^\d{5}$")
    diet: Annotated[list[Diet], Deduped] = Field(default_factory=list)
    allergies: Annotated[list[Allergen], Deduped] = Field(default_factory=list)
    # Canonical ingredient ids.
    dislikes: Annotated[list[uuid.UUID], Deduped] = Field(default_factory=list, max_length=200)
    cuisine_prefs: CuisinePrefs = Field(default_factory=CuisinePrefs)
    weekly_budget_cents: int | None = Field(default=None, gt=0, le=10_000_000)
    max_cook_minutes: int | None = Field(default=None, gt=0, le=1440)
    units: Literal["imperial", "metric"] = "imperial"


class ProfileOut(ProfileIn):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    onboarded_at: datetime | None
    created_at: datetime
    updated_at: datetime
