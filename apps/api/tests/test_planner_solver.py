from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from itertools import combinations, pairwise
from time import perf_counter
from uuid import UUID

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from ortools.sat.python import cp_model

from mise.planner.pool import PoolRecipe, PoolResult
from mise.planner.solver import (
    LockedMeal,
    RelaxedConstraint,
    SolverKind,
    SolveStatus,
    WeekSolution,
    solve_week,
)
from mise.pricing.packages import purchase_line
from mise.pricing.provider import IngredientInfo, PriceQuote
from mise.schemas.pantry import PantryItemIn
from mise.schemas.recipes import IngredientOut, RecipeOut

USER = UUID(int=1)
FLOUR = UUID(int=2)
OIL = UUID(int=3)
EGGS = UUID(int=4)
CUISINES = ("american", "mexican", "thai", "italian", "korean")
FLAVORS = ("savory", "spicy", "sweet", "tangy")
TEXTURES = ("crispy", "saucy", "tender")
NOW = datetime(2026, 1, 1, tzinfo=UTC)


def line(iid=FLOUR, qty="250", unit="g", *, optional=False):
    return IngredientOut(
        id=UUID(int=199),
        position=1,
        raw_text="ingredient",
        qty=Decimal(qty) if qty is not None else None,
        unit=unit,
        prep_note=None,
        optional=optional,
        ingredient_id=iid,
        canonical_name="ingredient" if iid else None,
        match_status="matched" if iid else "unmatched",
    )


def recipe(index, *, ingredients=(), **changes):
    return RecipeOut.model_validate(
        {
            "id": UUID(int=1000 + index),
            "title": f"Dinner {index}",
            "source_type": "manual",
            "source_url": None,
            "platform": None,
            "author_handle": None,
            "servings": 2,
            "cuisine": CUISINES[index % 4],
            "flavor_tags": [FLAVORS[index % 3]],
            "texture_tags": [TEXTURES[index % 3]],
            "cook_minutes": 30,
            "yields_leftovers": False,
            "leftover_servings": None,
            "leftover_base_tag": None,
            "consumes_leftover_tag": None,
            "image_path": None,
            "extraction_confidence": None,
            "notes": None,
            "est_cost_cents": None,
            "created_at": NOW,
            "updated_at": NOW,
            "ingredients": list(ingredients),
            "steps": [],
            **changes,
        }
    )


def quote(iid=FLOUR, *, size="1000", price=500, unit="g"):
    return PriceQuote(
        ingredient_id=iid,
        package_size=Decimal(size),
        package_price_cents=price,
        package_unit=unit,
        source="seed",
        confidence=1,
    )


@dataclass
class Scenario:
    recipes: list[RecipeOut]
    quotes: dict[UUID, PriceQuote] = field(default_factory=dict)
    pantry: dict[UUID, PantryItemIn] = field(default_factory=dict)
    catalog: dict[UUID, IngredientInfo] = field(default_factory=dict)

    def solve(self, budget, *, excluded=None, **kwargs):
        excluded = excluded or {}
        pool = PoolResult(
            eligible=[
                PoolRecipe(
                    r.id, USER, r.cook_minutes, tuple(i.ingredient_id for i in r.ingredients)
                )
                for r in self.recipes
                if r.id not in excluded
            ],
            excluded=excluded,
        )
        return solve_week(
            pool,
            {r.id: r for r in self.recipes},
            household_size=2,
            budget_cents=budget,
            catalog=self.catalog,
            quotes=self.quotes,
            pantry=self.pantry,
            **kwargs,
        )


def assert_week(solution: WeekSolution, recipes: list[RecipeOut]):
    assert solution.status in (SolveStatus.OPTIMAL, SolveStatus.FEASIBLE)
    assert [m.day for m in solution.meals] == list(range(7))
    chosen = {m.recipe_id for m in solution.meals}
    assert len(chosen) == 7
    by_id = {r.id: r for r in recipes}
    dinners = [by_id[m.recipe_id] for m in solution.meals]
    cuisines = [r.cuisine.strip().lower() for r in dinners]
    assert all(a != b for a, b in pairwise(cuisines))
    assert len(set(cuisines)) >= 4
    assert len({r.flavor_tags[0] for r in dinners}) >= 3
    assert set(TEXTURES) <= {tag for r in dinners for tag in r.texture_tags}
    for current in solution.meals:
        if current.leftover_from_day is None:
            continue
        assert current.day - 1 == current.leftover_from_day
        source = solution.meals[current.leftover_from_day]
        assert source.leftover_from_day is None
        assert (
            by_id[source.recipe_id].leftover_base_tag
            == by_id[current.recipe_id].consumes_leftover_tag
        )
        assert source.servings == 2 + by_id[source.recipe_id].leftover_servings


@given(
    quantities=st.lists(st.integers(25, 425), min_size=9, max_size=9),
    pantry_g=st.integers(0, 900),
    budget=st.integers(300, 3500),
    package_g=st.integers(300, 1000),
    price=st.integers(100, 600),
)
@settings(max_examples=35, deadline=None)
def test_budget_and_adjacency_invariant(quantities, pantry_g, budget, package_g, price):
    recipes = [recipe(i, ingredients=[line(qty=q)]) for i, q in enumerate(quantities)]
    scenario = Scenario(
        recipes,
        {FLOUR: quote(size=package_g, price=price)},
        {FLOUR: PantryItemIn(ingredient_id=FLOUR, quantity=Decimal(pantry_g), unit="g")},
    )
    solution = scenario.solve(budget, perishable=frozenset({FLOUR}))
    # All seven-recipe subsets have enough texture/flavor coverage and can be ordered
    # without adjacent duplicates. Check the cheapest selection with all four cuisines.
    least_need = min(
        sum(quantities[i] for i in week)
        for week in combinations(range(9), 7)
        if len({recipes[i].cuisine for i in week}) == 4
    )
    least_packages = (max(0, least_need - pantry_g) + package_g - 1) // package_g
    if least_packages * price + 300 > budget:
        assert solution.status == SolveStatus.INFEASIBLE
        assert not solution.meals
        return
    assert_week(solution, recipes)
    expected = purchase_line(
        need_qty=sum(Decimal(quantities[m.recipe_id.int - 1000]) for m in solution.meals),
        need_unit="g",
        have_qty=Decimal(pantry_g),
        have_unit="g",
        package_size=Decimal(package_g),
        package_unit="g",
        package_price_cents=price,
    )
    assert solution.purchases[FLOUR] == expected
    assert solution.total_cost_cents == expected.cost_cents + 300 <= budget


def test_leftover_batch_and_shared_pantry_at_exact_package_boundary():
    recipes = [
        recipe(
            0,
            ingredients=[line(qty="0.5", unit="kg")],
            yields_leftovers=True,
            leftover_servings=2,
            leftover_base_tag="dough",
        ),
        recipe(1, ingredients=[line(qty="250")], consumes_leftover_tag="dough"),
        *[recipe(i, ingredients=[line(qty="150")]) for i in range(2, 7)],
    ]
    scenario = Scenario(
        recipes,
        {FLOUR: quote()},
        {FLOUR: PantryItemIn(ingredient_id=FLOUR, quantity=Decimal("1"), unit="kg")},
    )
    # A regular week needs 1500 g. A linked week needs 2000 g.
    locked = {1: LockedMeal(recipes[1].id, leftover_of=recipes[0].id)}
    solution = scenario.solve(800, locked=locked)
    assert_week(solution, recipes)
    assert solution.meals[1].leftover_from_day == 0
    assert solution.meals[0].servings == 4
    assert solution.purchases[FLOUR].packages == 1
    assert solution.purchases[FLOUR].buy_qty == 1000
    assert solution.purchases[FLOUR].waste_qty == 0
    assert solution.total_cost_cents == 800
    assert scenario.solve(799, locked=locked).status == SolveStatus.INFEASIBLE

    # The batch crosses a package boundary while the regular week still fits.
    scenario.pantry[FLOUR] = PantryItemIn(ingredient_id=FLOUR, quantity=Decimal("999"), unit="g")
    assert scenario.solve(800, locked=locked).status == SolveStatus.INFEASIBLE
    regular = scenario.solve(800)
    assert_week(regular, recipes)
    assert all(d.servings == 2 and d.leftover_from_day is None for d in regular.meals)


def test_unknown_pantry_staples_unpriced_and_free_packages():
    recipes = [
        recipe(
            i,
            ingredients=[
                line(FLOUR, "250"),
                line(OIL, None, None),
                line(EGGS, "1", "each"),
                line(None, None, None, optional=True),
            ],
        )
        for i in range(7)
    ]
    unpriced = recipe(7, ingredients=[line(None, "1", "each")])
    scenario = Scenario(
        recipes + [unpriced],
        {EGGS: quote(EGGS, size="6", price=0, unit="each")},
        {FLOUR: PantryItemIn(ingredient_id=FLOUR)},
        {OIL: IngredientInfo(OIL, "oil", None, None, is_staple=True)},
    )
    solution = scenario.solve(300)
    assert_week(solution, recipes)
    assert set(solution.unpriced_recipes) == {unpriced.id}
    assert solution.total_cost_cents == 300
    assert solution.purchases[EGGS].packages == 2
    assert solution.purchases[EGGS].waste_qty == 5
    assert scenario.solve(299).status == SolveStatus.INFEASIBLE

    # Quantified coverage is capped across the entire week even with no price quote.
    scenario.pantry[FLOUR] = PantryItemIn(ingredient_id=FLOUR, quantity=1750, unit="g")
    assert_week(scenario.solve(300), recipes)
    scenario.pantry[FLOUR] = PantryItemIn(ingredient_id=FLOUR, quantity=1749, unit="g")
    assert scenario.solve(300).status == SolveStatus.INFEASIBLE


@pytest.mark.parametrize("violation", ["adjacent", "duplicate", "texture", "flavor", "cuisines"])
def test_hard_constraints_can_make_week_infeasible(violation):
    recipes = [recipe(i) for i in range(7)]
    locks = {}
    if violation == "adjacent":
        locks = {0: LockedMeal(recipes[0].id), 1: LockedMeal(recipes[4].id)}
    elif violation == "duplicate":
        locks = {0: LockedMeal(recipes[0].id), 2: LockedMeal(recipes[0].id)}
    elif violation == "texture":
        recipes = [r.model_copy(update={"texture_tags": ["crispy", "saucy"]}) for r in recipes]
    elif violation == "flavor":
        recipes = [r.model_copy(update={"flavor_tags": list(FLAVORS)}) for r in recipes]
    else:
        # A required fourth cuisine is only available on a recipe with unknown costs.
        recipes = [
            recipe(i, ingredients=[line(None, None, None)] if i == 3 else ()) for i in range(8)
        ]
        recipes[7] = recipe(7, cuisine="thai")
    solution = Scenario(recipes).solve(300, locked=locks)
    assert solution.status == SolveStatus.INFEASIBLE
    assert not solution.meals


@pytest.mark.parametrize("producer_case", ["valid", "too_few", "same_cuisine", "wrong_tag"])
def test_leftover_pair_from_immediately_previous_fresh_dinner(producer_case):
    recipes = [
        recipe(
            0,
            yields_leftovers=True,
            leftover_servings=1 if producer_case == "too_few" else 2,
            leftover_base_tag="other" if producer_case == "wrong_tag" else "rice",
        ),
        recipe(
            1,
            consumes_leftover_tag="rice",
            cuisine="AMERICAN" if producer_case == "same_cuisine" else "mexican",
        ),
        *[recipe(i) for i in range(2, 7)],
    ]
    solution = Scenario(recipes).solve(
        300, locked={3: LockedMeal(recipes[1].id, leftover_of=recipes[0].id)}
    )
    if producer_case == "valid":
        assert_week(solution, recipes)
        assert solution.meals[2].servings == 4
        assert solution.meals[3].leftover_from_day == 2
        unlocked = Scenario(recipes).solve(300)
        assert_week(unlocked, recipes)
        assert sum(meal.leftover_from_day is not None for meal in unlocked.meals) == 1
    else:
        assert solution.status == SolveStatus.INFEASIBLE


def test_sixty_candidate_week_under_five_seconds():
    items = [UUID(int=300 + i) for i in range(12)]
    recipes = [
        recipe(
            i,
            cuisine=CUISINES[i % 5],
            flavor_tags=[FLAVORS[i % 4]],
            ingredients=[
                line(items[i % 12], qty=80 + 10 * (i % 5)),
                line(items[(i + 3) % 12], qty=125),
                line(items[(i + 5) % 12], qty=75),
            ],
            yields_leftovers=i % 5 == 0,
            leftover_servings=2 if i % 5 == 0 else None,
            leftover_base_tag="base" if i % 5 == 0 else None,
            consumes_leftover_tag="base" if i % 5 in (1, 2) else None,
        )
        for i in range(60)
    ]
    scenario = Scenario(
        recipes,
        {iid: quote(iid, size="500", price=150 + 10 * i) for i, iid in enumerate(items)},
        {items[0]: PantryItemIn(ingredient_id=items[0], quantity=125, unit="g")},
    )
    # Measure the full solve call, including model construction and solution extraction.
    started = perf_counter()
    solution = scenario.solve(2400, perishable=frozenset(items[:6]), time_limit_seconds=4.5)
    elapsed = perf_counter() - started
    print(f"60 candidates: {elapsed:.3f}s wall-clock ({solution.status})")
    assert_week(solution, recipes)
    assert solution.total_cost_cents <= 2400
    assert elapsed < 5


@pytest.mark.parametrize("rung", [0, 1, 2, 3])
def test_recovery_uses_the_first_feasible_rung(rung):
    recipes = [recipe(i) for i in range(7)]
    locks = {}
    if rung >= 1:
        recipes = [r.model_copy(update={"texture_tags": ["crispy"]}) for r in recipes]
    if rung >= 2:
        # The fourth cuisine is in the eligible pool but cannot be priced.
        recipes[3] = recipe(3, ingredients=[line(None)])
        recipes.append(recipe(7, cuisine="thai"))
    if rung == 3:
        locks = {0: LockedMeal(recipes[0].id), 1: LockedMeal(recipes[4].id)}
    result = Scenario(recipes).solve(300, recover=True, locked=locks)
    assert result.status in (SolveStatus.OPTIMAL, SolveStatus.FEASIBLE)
    assert result.solver == SolverKind.CPSAT
    assert result.relaxed_constraints == tuple(RelaxedConstraint)[:rung]
    dinners = [{r.id: r for r in recipes}[m.recipe_id] for m in result.meals]
    assert sum(a.cuisine == b.cuisine for a, b in pairwise(dinners)) == int(rung == 3)
    assert all(dinners[day].id == lock.recipe_id for day, lock in locks.items())


def test_recovery_does_not_allow_two_adjacent_repeats_or_duplicate_locks():
    recipes = [recipe(i) for i in range(7)]
    for locks in (
        {
            0: LockedMeal(recipes[0].id),
            1: LockedMeal(recipes[4].id),
            3: LockedMeal(recipes[1].id),
            4: LockedMeal(recipes[5].id),
        },
        {0: LockedMeal(recipes[0].id), 4: LockedMeal(recipes[0].id)},
    ):
        result = Scenario(recipes).solve(300, recover=True, locked=locks)
        assert result.status == SolveStatus.INFEASIBLE
        assert result.min_feasible_budget_cents is None
        assert result.feasible_budget_cents is None
        assert not result.meals


@pytest.mark.parametrize("proven", [True, False])
def test_budget_diagnosis_uses_cheapest_package_cost_and_reports_proof(monkeypatch, proven):
    recipes = [recipe(i, ingredients=[line(qty=600 if i < 2 else 100)]) for i in range(9)]
    scenario = Scenario(recipes, {FLOUR: quote()})
    if not proven:
        solve = cp_model.CpSolver.solve

        def with_unproven_incumbent(self, model):
            status = solve(self, model)
            if status == cp_model.OPTIMAL:
                return cp_model.FEASIBLE
            return status

        monkeypatch.setattr(cp_model.CpSolver, "solve", with_unproven_incumbent)

    result = scenario.solve(799, recover=True)
    assert result.status == SolveStatus.INFEASIBLE
    assert result.min_feasible_budget_cents == (800 if proven else None)
    assert result.feasible_budget_cents == (None if proven else 800)
    assert result.total_cost_cents is None
    assert not result.meals
    assert not result.purchases
    assert scenario.solve(800, recover=True).total_cost_cents == 800


def test_total_time_limit_stops_the_ladder_before_retry_and_diagnosis():
    recipes = [recipe(i, ingredients=[line(qty=200)]) for i in range(7)]
    scenario = Scenario(recipes, {FLOUR: quote()})
    out = scenario.solve(
        800, recover=True, allow_ai_fill_retry=True, total_time_limit_seconds=0.000001
    )
    assert out.status == SolveStatus.INFEASIBLE
    assert not out.retry_with_ai_fill and out.min_feasible_budget_cents is None
    ample = scenario.solve(800, recover=True, allow_ai_fill_retry=True, total_time_limit_seconds=60)
    assert ample.retry_with_ai_fill


def test_ai_fill_retry_boundary_precedes_budget_diagnosis():
    recipes = [recipe(i, ingredients=[line(qty=200)]) for i in range(7)]
    scenario = Scenario(recipes, {FLOUR: quote()})
    first = scenario.solve(800, recover=True, allow_ai_fill_retry=True)
    assert first.status == SolveStatus.INFEASIBLE
    assert first.retry_with_ai_fill
    assert first.min_feasible_budget_cents is None

    diagnosed = scenario.solve(800, recover=True, allow_ai_fill_retry=False)
    assert not diagnosed.retry_with_ai_fill
    assert diagnosed.min_feasible_budget_cents == 1300

    scenario.recipes.extend(recipe(i) for i in range(7, 11))
    filled = scenario.solve(800, recover=True, allow_ai_fill_retry=False)
    assert_week(filled, scenario.recipes)
    assert filled.relaxed_constraints == ()
    assert filled.total_cost_cents == 800


@pytest.mark.parametrize("failure", ["timeout", "invalid", "exception"])
def test_greedy_preserves_package_budget_locks_and_filtered_pool(monkeypatch, failure):
    def fail(self, model):
        if failure == "exception":
            raise RuntimeError("solver unavailable")
        return cp_model.UNKNOWN if failure == "timeout" else cp_model.MODEL_INVALID

    monkeypatch.setattr(cp_model.CpSolver, "solve", fail)
    recipes = [
        recipe(
            0,
            ingredients=[line(qty=200)],
            yields_leftovers=True,
            leftover_servings=2,
            leftover_base_tag="dough",
        ),
        recipe(1, ingredients=[line(qty=100)], consumes_leftover_tag="dough"),
        *[recipe(i, ingredients=[line(qty=100)]) for i in range(2, 7)],
        recipe(7),
    ]
    locks = {1: LockedMeal(recipes[1].id, recipes[0].id), 6: LockedMeal(recipes[6].id)}
    scenario = Scenario(recipes, {FLOUR: quote()})
    excluded = {recipes[7].id: "allergen"}
    result = scenario.solve(800, recover=True, locked=locks, excluded=excluded)
    assert_week(result, recipes)
    assert result.solver == SolverKind.GREEDY
    assert result.relaxed_constraints == ()
    assert result.total_cost_cents == 800
    assert result.purchases[FLOUR].packages == 1
    assert result.meals[0].recipe_id == recipes[0].id
    assert result.meals[0].servings == 4
    assert result.meals[1].leftover_from_day == 0
    assert result.meals[6].recipe_id == recipes[6].id
    assert recipes[7].id not in {m.recipe_id for m in result.meals}
    failed = scenario.solve(799, recover=True, locked=locks, excluded=excluded)
    assert (
        failed.status
        == {
            "timeout": SolveStatus.UNKNOWN,
            "invalid": SolveStatus.MODEL_INVALID,
            "exception": SolveStatus.ERROR,
        }[failure]
    )
    assert not failed.meals
    assert failed.min_feasible_budget_cents is None
    assert not scenario.solve(
        800, recover=True, locked={3: LockedMeal(recipes[7].id)}, excluded=excluded
    ).meals


def test_greedy_only_upgrades_an_optional_leftover_batch_when_affordable(monkeypatch):
    monkeypatch.setattr(cp_model.CpSolver, "solve", lambda self, model: cp_model.UNKNOWN)
    recipes = [
        recipe(
            0,
            ingredients=[line(qty=400)],
            yields_leftovers=True,
            leftover_servings=2,
            leftover_base_tag="dough",
        ),
        recipe(1, ingredients=[line(qty=100)], consumes_leftover_tag="dough"),
        *[recipe(i, ingredients=[line(qty=100)]) for i in range(2, 7)],
    ]
    scenario = Scenario(recipes, {FLOUR: quote()})
    locks = {day: LockedMeal(r.id) for day, r in enumerate(recipes) if day != 1}
    for budget, batch_size, source_day in ((800, 2, None), (1300, 4, 0)):
        result = scenario.solve(budget, recover=True, locked=locks)
        assert_week(result, recipes)
        assert result.solver == SolverKind.GREEDY
        assert result.total_cost_cents == budget
        assert result.meals[0].servings == batch_size
        assert result.meals[1].leftover_from_day == source_day


# --- plan edits (JYR-33): forbidden recipes and the two extra lock modes ---


def _leftover_week():
    """Seven dinners that must all be used; 0 produces "dough", 1 and 7 consume it."""
    recipes = [
        recipe(
            0,
            ingredients=[line(qty="200")],
            yields_leftovers=True,
            leftover_servings=2,
            leftover_base_tag="dough",
        ),
        recipe(1, ingredients=[line(qty="100")], consumes_leftover_tag="dough"),
        *[recipe(i, ingredients=[line(qty="100")]) for i in range(2, 7)],
        recipe(7, ingredients=[line(qty="100")], consumes_leftover_tag="dough"),
        recipe(
            8,
            ingredients=[line(qty="200")],
            yields_leftovers=True,
            leftover_servings=2,
            leftover_base_tag="dough",
        ),
    ]
    return recipes, Scenario(recipes, {FLOUR: quote()})


def test_forbidden_recipes_are_kept_off_that_day_only():
    recipes = [recipe(i, ingredients=[line(qty="100")]) for i in range(9)]
    scenario = Scenario(recipes, {FLOUR: quote()})
    free = scenario.solve(5000)
    assert_week(free, recipes)
    first = free.meals[3].recipe_id
    again = scenario.solve(5000, forbidden={3: frozenset({first})})
    assert_week(again, recipes)
    assert again.meals[3].recipe_id != first
    with pytest.raises(ValueError, match="between 0 and 6"):
        scenario.solve(5000, forbidden={7: frozenset({first})})


def test_forbidding_every_recipe_that_fits_a_locked_week_is_infeasible():
    recipes = [recipe(i, ingredients=[line(qty="100")]) for i in range(7)]
    scenario = Scenario(recipes, {FLOUR: quote()})
    locks = {d: LockedMeal(r.id) for d, r in enumerate(recipes) if d != 2}
    assert scenario.solve(5000, locked=locks).meals[2].recipe_id == recipes[2].id
    blocked = scenario.solve(5000, locked=locks, forbidden={2: frozenset({recipes[2].id})})
    assert not blocked.meals and blocked.status == SolveStatus.INFEASIBLE


def test_leftover_free_lock_fixes_the_recipe_and_leaves_the_link_open():
    recipes, scenario = _leftover_week()
    # Day 0 and day 1 are fixed; the link between them is the solver's choice (it takes it).
    locks = {
        0: LockedMeal(recipes[0].id, leftover_free=True),
        1: LockedMeal(recipes[1].id, leftover_free=True),
    }
    linked = scenario.solve(5000, locked=locks)
    assert_week(linked, recipes)
    assert linked.meals[1].recipe_id == recipes[1].id
    assert linked.meals[1].leftover_from_day == 0 and linked.meals[0].servings == 4
    # The default lock on a consumer forbids the link; leftover_free does not.
    fresh = scenario.solve(5000, locked={1: LockedMeal(recipes[1].id)})
    assert fresh.meals[1].leftover_from_day is None


def test_reuses_leftover_lock_needs_a_producer_the_day_before():
    recipes, scenario = _leftover_week()
    locks = {1: LockedMeal(recipes[1].id, reuses_leftover=True)}
    solution = scenario.solve(5000, locked=locks)
    assert_week(solution, recipes)
    assert solution.meals[1].leftover_from_day == 0
    # With every producer forbidden on day 0, the locked dependent cannot be served.
    banned = frozenset({recipes[0].id, recipes[8].id})
    assert not scenario.solve(5000, locked=locks, forbidden={0: banned}).meals
    # Nothing can feed day 0.
    assert not scenario.solve(
        5000, locked={0: LockedMeal(recipes[1].id, reuses_leftover=True)}
    ).meals


def test_a_locked_meal_takes_at_most_one_leftover_rule():
    rid = UUID(int=5)
    with pytest.raises(ValueError, match="at most one"):
        LockedMeal(rid, leftover_of=UUID(int=6), reuses_leftover=True)
    with pytest.raises(ValueError, match="at most one"):
        LockedMeal(rid, reuses_leftover=True, leftover_free=True)


def test_greedy_honors_forbidden_and_gives_up_on_reuses_leftover(monkeypatch):
    monkeypatch.setattr(cp_model.CpSolver, "solve", lambda self, model: cp_model.UNKNOWN)
    recipes = [recipe(i, ingredients=[line(qty="100")]) for i in range(9)]
    scenario = Scenario(recipes, {FLOUR: quote()})
    locks = {d: LockedMeal(recipes[d].id) for d in range(7) if d != 3}
    free = scenario.solve(5000, recover=True, locked=locks)
    assert free.solver == SolverKind.GREEDY
    first = free.meals[3].recipe_id
    again = scenario.solve(5000, recover=True, locked=locks, forbidden={3: frozenset({first})})
    assert again.solver == SolverKind.GREEDY and again.meals[3].recipe_id != first
    assert_week(again, recipes)

    chain, chain_scenario = _leftover_week()
    gave_up = chain_scenario.solve(
        5000, recover=True, locked={1: LockedMeal(chain[1].id, reuses_leftover=True)}
    )
    assert not gave_up.meals
