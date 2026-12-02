"""Per-meal cost shares of a solved week. Pure.

Each purchase line's cost is split across the meals that use the ingredient, in proportion to
the quantity each meal needs, with largest-remainder rounding so the shares add up to the line
cost exactly. The weekly staples allowance is not split: it stays a plan-level amount, so the
meal costs sum to the purchases total, which is `total_est_cents` minus the allowance.
"""

import uuid
from collections import defaultdict
from collections.abc import Mapping

from mise.planner.ingredients import Supply, UnpricedRecipe, recipe_quantities
from mise.planner.solver import WeekSolution
from mise.schemas.recipes import RecipeOut


def split_cost(total: int, weights: Mapping[int, int]) -> dict[int, int]:
    """Split `total` cents across the keys of `weights` by weight, largest remainder first
    (ties go to the lower key). The shares always sum to `total` when any weight is positive."""
    weight_sum = sum(weights.values())
    if total <= 0 or weight_sum <= 0:
        return dict.fromkeys(weights, 0)
    shares = {key: total * weight // weight_sum for key, weight in weights.items()}
    order = sorted(weights, key=lambda key: (-(total * weights[key] % weight_sum), key))
    for key in order[: total - sum(shares.values())]:
        shares[key] += 1
    return shares


def meal_costs(
    solution: WeekSolution,
    recipes: Mapping[uuid.UUID, RecipeOut],
    supplies: Mapping[uuid.UUID, Supply],
) -> dict[int, int]:
    """Cents per planned day. A purchase no meal's quantities explain is left unassigned."""
    quantities: dict[int, dict[uuid.UUID, int]] = {}
    for meal in solution.meals:
        try:
            quantities[meal.day] = recipe_quantities(
                recipes[meal.recipe_id], meal.servings, supplies
            )
        except UnpricedRecipe:
            quantities[meal.day] = {}
    costs: dict[int, int] = defaultdict(int)
    for meal in solution.meals:
        costs[meal.day] += 0
    for iid, line in solution.purchases.items():
        weights = {day: q[iid] for day, q in quantities.items() if q.get(iid, 0) > 0}
        for day, cents in split_cost(line.cost_cents, weights).items():
            costs[day] += cents
    return dict(costs)
