"""Plan edits, pure part (SSD 6.7): which days a swap or a regeneration fixes, the bounded
solves that list and apply swaps, and the week to store afterwards. No database access, no
model call, no logging.

A swap re-solves the week with every other dinner fixed: its recipe, and whether it reuses
leftovers. Two things are left open besides the swapped dinner itself:

* a dependent leftover dinner (the next day's dinner reused this one's leftovers) that is not
  locked is re-solved together with the swap, because its producer is going away;
* a dependent that is locked stays. The new recipe must then be able to feed it, or the swap is
  refused (`can_feed`, and the solver's `reuses_leftover` lock).

Solves are bounded: `ATTEMPT_SECONDS` per CP-SAT attempt and a total per call. Nothing here
changes the pool, so the hard allergy, diet, dislike, cook-time and budget rules of the original
plan hold for every alternative.
"""

import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from mise.db.plans import EditMeal, PlanMealWrite, ReadyPlan
from mise.planner.costs import meal_costs
from mise.planner.ingredients import supplies_for
from mise.planner.notes import finalize_notes, notes_input_for
from mise.planner.pool import PoolResult
from mise.planner.solver import LockedMeal, WeekSolution, variety_score
from mise.pricing.provider import IngredientInfo, PriceQuote
from mise.schemas.pantry import PantryItemOut
from mise.schemas.recipes import RecipeOut

ALTERNATIVES = 3
ATTEMPT_SECONDS = 2.0  # one CP-SAT attempt in an edit
SOLVE_SECONDS = 4.0  # one solve call, whatever its ladder does
ALTERNATIVES_TOTAL_SECONDS = 9.0
SWAP_TOTAL_SECONDS = 6.0

Solve = Callable[..., WeekSolution]


def _tag(value: str | None) -> str:
    return value.strip().casefold() if value else ""


def producer_of(by_day: Mapping[int, EditMeal], meal: EditMeal) -> EditMeal | None:
    return None if meal.leftover_from_day is None else by_day.get(meal.leftover_from_day)


# --- regeneration ---


def regeneration_locks(meals: Sequence[EditMeal]) -> dict[int, LockedMeal]:
    """The user's locked dinners as solver locks. A locked dinner that reuses leftovers also
    pins its producer's recipe (the link is part of what was locked)."""
    by_day = {m.day: m for m in meals}
    locks: dict[int, LockedMeal] = {}
    for meal in meals:
        if meal.locked:
            producer = producer_of(by_day, meal)
            locks[meal.day] = LockedMeal(
                meal.recipe_id, leftover_of=None if producer is None else producer.recipe_id
            )
    return locks


def pinned_recipes(meals: Sequence[EditMeal]) -> dict[int, uuid.UUID]:
    """Day -> recipe for every dinner a regeneration must keep: the locked ones and the
    producers they reuse."""
    by_day = {m.day: m for m in meals}
    pinned: dict[int, uuid.UUID] = {}
    for meal in meals:
        if meal.locked:
            pinned[meal.day] = meal.recipe_id
            if (producer := producer_of(by_day, meal)) is not None:
                pinned[producer.day] = producer.recipe_id
    return pinned


# --- swaps ---


@dataclass(frozen=True)
class SwapSetup:
    day: int
    locks: Mapping[int, LockedMeal]  # every dinner that stays (the swapped one is not in it)
    fixed: Mapping[int, uuid.UUID]  # day -> the recipe that must come back unchanged
    free_dependent: int | None  # an unlocked leftover dinner re-solved with the swap
    locked_dependent: int | None  # a locked leftover dinner the new recipe must feed


def swap_setup(meals: Sequence[EditMeal], day: int) -> SwapSetup:
    by_day = {m.day: m for m in meals}
    after = by_day.get(day + 1)
    dependent = day + 1 if after is not None and after.leftover_from_day == day else None
    free = dependent if dependent is not None and not by_day[dependent].locked else None
    locked_dep = dependent if dependent is not None and by_day[dependent].locked else None
    locks: dict[int, LockedMeal] = {}
    for meal in meals:
        if meal.day in (day, free):
            continue
        if meal.day == locked_dep:
            locks[meal.day] = LockedMeal(meal.recipe_id, reuses_leftover=True)
        else:
            producer = producer_of(by_day, meal)
            locks[meal.day] = LockedMeal(
                meal.recipe_id, leftover_of=None if producer is None else producer.recipe_id
            )
    return SwapSetup(day, locks, {d: lock.recipe_id for d, lock in locks.items()}, free, locked_dep)


def can_feed(producer: RecipeOut, consumer: RecipeOut, household_size: int) -> bool:
    """Whether `producer` leaves a full household's portion of the leftovers `consumer` uses."""
    return bool(
        producer.yields_leftovers
        and (producer.leftover_servings or 0) >= household_size
        and _tag(producer.leftover_base_tag)
        and _tag(producer.leftover_base_tag) == _tag(consumer.consumes_leftover_tag)
    )


def _accepted(solution: WeekSolution, setup: SwapSetup, allowed: frozenset[str]) -> bool:
    """A swap may not change a dinner that stays, and may not loosen the week's variety rules
    beyond what the plan already relaxed."""
    if not solution.meals or solution.total_cost_cents is None:
        return False
    if {c.value for c in solution.relaxed_constraints} - allowed:
        return False
    return all(
        setup.fixed.get(meal.day, meal.recipe_id) == meal.recipe_id for meal in solution.meals
    )


def _meal_on(solution: WeekSolution, day: int) -> uuid.UUID:
    return next(m.recipe_id for m in solution.meals if m.day == day)


def _solve(
    solve: Solve,
    pool: PoolResult,
    details: Mapping[uuid.UUID, RecipeOut],
    solve_args: Mapping[str, Any],
    *,
    locked: Mapping[int, LockedMeal],
    forbidden: Mapping[int, frozenset[uuid.UUID]],
    seconds: float,
) -> WeekSolution:
    return solve(
        pool,
        details,
        **solve_args,
        locked=locked,
        forbidden=forbidden,
        time_limit_seconds=ATTEMPT_SECONDS,
        total_time_limit_seconds=seconds,
        recover=True,
        allow_ai_fill_retry=False,
    )


def find_alternatives(
    solve: Solve,
    pool: PoolResult,
    details: Mapping[uuid.UUID, RecipeOut],
    solve_args: Mapping[str, Any],
    setup: SwapSetup,
    current: uuid.UUID,
    allowed_relaxed: frozenset[str],
    *,
    limit: int = ALTERNATIVES,
    total_seconds: float = ALTERNATIVES_TOTAL_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> list[WeekSolution]:
    """Up to `limit` whole-week solutions that differ on the swapped day, best first.

    One solve per alternative: the swapped day (and an unlocked dependent) is free, everything
    else is fixed, and every recipe already listed (and the current one) is forbidden that day.
    Stops at the first solve with no acceptable week or when the time is used up. The plan's
    own total is the budget ceiling, so every result keeps the budget rule."""
    deadline = clock() + total_seconds
    forbidden = {setup.day: frozenset({current})}
    found: list[WeekSolution] = []
    while len(found) < limit and (left := deadline - clock()) >= 1.0:
        solution = _solve(
            solve,
            pool,
            details,
            solve_args,
            locked=setup.locks,
            forbidden=forbidden,
            seconds=min(left, SOLVE_SECONDS),
        )
        if not _accepted(solution, setup, allowed_relaxed):
            break
        found.append(solution)
        forbidden = {setup.day: forbidden[setup.day] | {_meal_on(solution, setup.day)}}
    return found


def solve_swap(
    solve: Solve,
    pool: PoolResult,
    details: Mapping[uuid.UUID, RecipeOut],
    solve_args: Mapping[str, Any],
    setup: SwapSetup,
    recipe_id: uuid.UUID,
    allowed_relaxed: frozenset[str],
    *,
    total_seconds: float = SWAP_TOTAL_SECONDS,
) -> WeekSolution | None:
    """The week with `recipe_id` on the swapped day, or None when no week keeps the rules."""
    locks = {**setup.locks, setup.day: LockedMeal(recipe_id, leftover_free=True)}
    solution = _solve(
        solve,
        pool,
        details,
        solve_args,
        locked=locks,
        forbidden={},
        seconds=total_seconds,
    )
    if (
        not _accepted(solution, setup, allowed_relaxed)
        or _meal_on(solution, setup.day) != recipe_id
    ):
        return None
    return solution


# --- the week to store ---


def ready_plan_for(
    solution: WeekSolution,
    details: Mapping[uuid.UUID, RecipeOut],
    catalog_info: Mapping[uuid.UUID, IngredientInfo],
    quotes: Mapping[uuid.UUID, PriceQuote],
    pantry: Mapping[uuid.UUID, PantryItemOut],
    *,
    household_size: int,
    budget_cents: int,
) -> ReadyPlan:
    """A solved week as the rows to store, with deterministic text: per-meal costs from the
    solution's purchases, and the template explanation and leftover notes. The model is never
    asked, and no earlier model text is carried over, so nothing in the plan describes a week
    that no longer exists."""
    assert solution.total_cost_cents is not None
    costs = meal_costs(solution, details, supplies_for(catalog_info, quotes, pantry))
    inp = notes_input_for(
        solution, details, catalog_info, household_size=household_size, budget_cents=budget_cents
    )
    notes = finalize_notes(inp, None)
    return ReadyPlan(
        meals=[
            PlanMealWrite(
                day=m.day,
                recipe_id=m.recipe_id,
                servings=m.servings,
                leftover_from_day=m.leftover_from_day,
                transformation_note=(
                    notes.notes.get(m.day) if m.leftover_from_day is not None else None
                ),
                est_cost_cents=costs.get(m.day),
            )
            for m in solution.meals
        ],
        total_est_cents=solution.total_cost_cents,
        solver=solution.solver.value,
        relaxed_constraints=[c.value for c in solution.relaxed_constraints],
        explanation=notes.explanation,
        notes_source=notes.source,
        variety_score=variety_score([details[m.recipe_id] for m in solution.meals]),
    )
