"""Candidate pool and hard filters (SSD 6.2). Pure: no database access, no logging.

`build_pool(recipes, profile, catalog)` returns the eligible recipes and, for every excluded
recipe, exactly one reason. Rules are checked in this order and the first match wins:

1. `not_owned`: the recipe's user_id is not the profile owner.
2. `allergen`: any matched ingredient's catalog allergens intersect `profile.allergies`.
3. `unmatched_with_allergies`: the profile has at least one allergy and the recipe has any line
   that is not resolved to a catalog ingredient (ingredient_id is null, or not in the catalog).
   Unknown is unsafe, so even one unmatched line excludes the whole recipe. With an empty allergy
   list, unmatched lines never exclude.
4. `diet`: any matched ingredient violates a profile diet (rules table in `planner/diet.py`).
5. `disliked`: any ingredient id on the recipe is in `profile.dislikes`.
6. `too_long`: `profile.max_cook_minutes` is set and the recipe's `cook_minutes` is greater than
   it. A recipe with unknown cook_minutes is kept (no data is not a safety risk).

Optional ingredient lines count like any other: safety and diet checks are not relaxed for them.
"""

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Literal

from mise.planner.diet import CatalogIngredient, violates_diet

ExclusionReason = Literal[
    "allergen", "unmatched_with_allergies", "diet", "disliked", "too_long", "not_owned"
]
REASONS: tuple[ExclusionReason, ...] = (
    "allergen",
    "unmatched_with_allergies",
    "diet",
    "disliked",
    "too_long",
    "not_owned",
)


@dataclass(frozen=True)
class PoolRecipe:
    id: uuid.UUID
    user_id: uuid.UUID
    cook_minutes: int | None
    # One entry per recipe_ingredients line; None means the line is unmatched (raw text only).
    ingredient_ids: tuple[uuid.UUID | None, ...]


@dataclass(frozen=True)
class PoolProfile:
    user_id: uuid.UUID
    allergies: frozenset[str] = frozenset()
    diet: frozenset[str] = frozenset()
    dislikes: frozenset[uuid.UUID] = frozenset()
    max_cook_minutes: int | None = None


@dataclass(frozen=True)
class PoolResult:
    eligible: list[PoolRecipe] = field(default_factory=list)
    excluded: dict[uuid.UUID, ExclusionReason] = field(default_factory=dict)

    def counts(self) -> dict[ExclusionReason, int]:
        out: dict[ExclusionReason, int] = dict.fromkeys(REASONS, 0)
        for reason in self.excluded.values():
            out[reason] += 1
        return out


def _reason(
    recipe: PoolRecipe, profile: PoolProfile, catalog: Mapping[uuid.UUID, CatalogIngredient]
) -> ExclusionReason | None:
    if recipe.user_id != profile.user_id:
        return "not_owned"
    matched = [catalog[i] for i in recipe.ingredient_ids if i is not None and i in catalog]
    has_unmatched = len(matched) != len(recipe.ingredient_ids)
    if profile.allergies:
        if any(ing.allergens & profile.allergies for ing in matched):
            return "allergen"
        if has_unmatched:
            return "unmatched_with_allergies"
    if profile.diet and any(violates_diet(ing, profile.diet) for ing in matched):
        return "diet"
    if profile.dislikes and any(i in profile.dislikes for i in recipe.ingredient_ids if i):
        return "disliked"
    if (
        profile.max_cook_minutes is not None
        and recipe.cook_minutes is not None
        and recipe.cook_minutes > profile.max_cook_minutes
    ):
        return "too_long"
    return None


def build_pool(
    recipes: Iterable[PoolRecipe],
    profile: PoolProfile,
    ingredient_catalog: Mapping[uuid.UUID, CatalogIngredient],
) -> PoolResult:
    result = PoolResult()
    for recipe in recipes:
        reason = _reason(recipe, profile, ingredient_catalog)
        if reason is None:
            result.eligible.append(recipe)
        else:
            result.excluded[recipe.id] = reason
    return result
