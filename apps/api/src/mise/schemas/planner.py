"""Planner response schemas (SSD 6.2)."""

import uuid

from pydantic import BaseModel


class ExcludedCounts(BaseModel):
    allergen: int
    unmatched_with_allergies: int
    diet: int
    disliked: int
    too_long: int
    not_owned: int


class PoolOut(BaseModel):
    eligible_count: int
    eligible_recipe_ids: list[uuid.UUID]
    excluded: ExcludedCounts
