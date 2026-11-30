"""Diet rules table (SSD 6.2). Pure: no database, no logging.

An ingredient is *incompatible* with a diet when the diet's rule matches it. A recipe is
compatible when none of its matched ingredients are incompatible. The categories and allergen keys
come from the schema (`ingredient_category` enum, allergen keys in seed.sql); the diet keys are the
profile `Diet` enum. Nothing here invents a new value.

| diet        | excluded ingredients                                                          |
|-------------|-------------------------------------------------------------------------------|
| vegetarian  | category meat_seafood (except plant proteins), or allergen fish / shellfish    |
| pescatarian | category meat_seafood unless allergen fish / shellfish (or a plant protein)    |
| gluten_free | allergen wheat                                                                |
| dairy_free  | allergen milk (eggs are not dairy, so category dairy_eggs alone is not enough) |
| halal       | pork products (name-token heuristic, see PORK_TOKENS)                          |
| kosher      | pork products (same heuristic) and allergen shellfish                          |

Known gaps (the catalog carries no flags for these):
- `vegan` is not in the profile Diet enum, so there is no vegan rule.
- Tofu, tempeh and seitan are filed under meat_seafood in the catalog, so a name allow-list
  (PLANT_PROTEINS) keeps them out of the vegetarian and pescatarian meat rule.
- Pescatarian detects fish by the `fish` / `shellfish` allergen tag, so an untagged fish would be
  treated as meat (conservative).
- halal / kosher cannot be checked for alcohol, slaughter method, meat-and-dairy mixing, gelatin
  or rennet. Pork is matched by catalog-name tokens only.
- gluten_free only knows the `wheat` allergen, not barley or rye.
- Unmatched recipe lines cannot be checked against a diet, so they never exclude on diet.
"""

import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class CatalogIngredient:
    """The slice of a canonical `ingredients` row the planner needs."""

    id: uuid.UUID
    name: str
    category: str
    allergens: frozenset[str]


PLANT_PROTEINS = frozenset({"tofu", "silken tofu", "tempeh", "seitan"})
PORK_TOKENS = frozenset(
    {"pork", "bacon", "ham", "lard", "pepperoni", "salami", "chorizo", "prosciutto", "pancetta"}
)
_SEAFOOD_ALLERGENS = frozenset({"fish", "shellfish"})


def _is_meat_or_seafood(ing: CatalogIngredient) -> bool:
    return ing.category == "meat_seafood" and ing.name not in PLANT_PROTEINS


def _is_seafood(ing: CatalogIngredient) -> bool:
    return bool(ing.allergens & _SEAFOOD_ALLERGENS)


def _is_pork(ing: CatalogIngredient) -> bool:
    return any(tok in PORK_TOKENS for tok in ing.name.lower().split())


def _vegetarian(ing: CatalogIngredient) -> bool:
    return _is_meat_or_seafood(ing) or _is_seafood(ing)


def _pescatarian(ing: CatalogIngredient) -> bool:
    return _is_meat_or_seafood(ing) and not _is_seafood(ing)


def _gluten_free(ing: CatalogIngredient) -> bool:
    return "wheat" in ing.allergens


def _dairy_free(ing: CatalogIngredient) -> bool:
    return "milk" in ing.allergens


def _halal(ing: CatalogIngredient) -> bool:
    return _is_pork(ing)


def _kosher(ing: CatalogIngredient) -> bool:
    return _is_pork(ing) or "shellfish" in ing.allergens


# diet key -> predicate that is True when the ingredient is NOT allowed.
DIET_EXCLUDES: dict[str, Callable[[CatalogIngredient], bool]] = {
    "vegetarian": _vegetarian,
    "pescatarian": _pescatarian,
    "gluten_free": _gluten_free,
    "dairy_free": _dairy_free,
    "halal": _halal,
    "kosher": _kosher,
}


def violates_diet(ing: CatalogIngredient, diets: Iterable[str]) -> bool:
    """True when the ingredient breaks any of the given diets. Unknown diet keys are ignored."""
    return any(DIET_EXCLUDES[d](ing) for d in diets if d in DIET_EXCLUDES)
