"""Per-meal cost shares: they add up to the purchases total, deterministically."""

from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from mise.planner.costs import meal_costs, split_cost
from mise.planner.ingredients import supplies_for
from mise.planner.solver import PlannedMeal, SolverKind, SolveStatus, WeekSolution
from mise.pricing.packages import PurchaseLine
from mise.pricing.provider import IngredientInfo
from test_planner_solver import FLOUR, line, quote, recipe

CATALOG = {
    FLOUR: IngredientInfo(FLOUR, "flour", Decimal(1000), "g", False),
}


@given(
    total=st.integers(min_value=0, max_value=100_000),
    weights=st.dictionaries(st.integers(0, 6), st.integers(0, 5000), min_size=1, max_size=7),
)
def test_split_adds_up_and_is_fair(total: int, weights: dict[int, int]) -> None:
    shares = split_cost(total, weights)
    assert set(shares) == set(weights)
    if sum(weights.values()) == 0 or total == 0:
        assert sum(shares.values()) == 0
        return
    assert sum(shares.values()) == total
    for day, weight in weights.items():
        exact = total * weight / sum(weights.values())
        assert abs(shares[day] - exact) < 1


def test_ties_go_to_the_earlier_day() -> None:
    assert split_cost(1000, dict.fromkeys(range(7), 250)) == {
        0: 143,
        1: 143,
        2: 143,
        3: 143,
        4: 143,
        5: 143,
        6: 142,
    }
    assert split_cost(1000, dict.fromkeys(range(7), 250)) == split_cost(
        1000, dict.fromkeys(range(7), 250)
    )


@pytest.mark.parametrize("first_qty", ["250", "500"])
def test_meal_costs_sum_to_the_purchases(first_qty: str) -> None:
    recipes = [
        recipe(i, ingredients=[line(FLOUR, first_qty if i == 0 else "250")]) for i in range(7)
    ]
    cost = 1000
    solution = WeekSolution(
        SolveStatus.OPTIMAL,
        meals=tuple(PlannedMeal(i, recipes[i].id, 2, None) for i in range(7)),
        purchases={FLOUR: PurchaseLine(2, cost, Decimal(1750), Decimal(250))},
        total_cost_cents=cost + 300,
        solver=SolverKind.CPSAT,
    )
    supplies = supplies_for(CATALOG, {FLOUR: quote(FLOUR, price=500)}, {})
    costs = meal_costs(solution, {r.id: r for r in recipes}, supplies)
    assert sum(costs.values()) == cost
    assert set(costs) == set(range(7))
    if first_qty == "500":
        assert costs[0] == 2 * costs[1] or abs(costs[0] - 2 * costs[1]) <= 2
    assert meal_costs(solution, {r.id: r for r in recipes}, supplies) == costs


def test_a_meal_that_buys_nothing_costs_zero() -> None:
    recipes = [recipe(i, ingredients=[line(FLOUR)] if i else []) for i in range(7)]
    solution = WeekSolution(
        SolveStatus.OPTIMAL,
        meals=tuple(PlannedMeal(i, recipes[i].id, 2, None) for i in range(7)),
        purchases={FLOUR: PurchaseLine(2, 1000, Decimal(1500), Decimal(500))},
        total_cost_cents=1300,
    )
    supplies = supplies_for(CATALOG, {FLOUR: quote(FLOUR, price=500)}, {})
    costs = meal_costs(solution, {r.id: r for r in recipes}, supplies)
    assert costs[0] == 0 and sum(costs.values()) == 1000
