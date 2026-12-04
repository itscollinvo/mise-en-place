"""Plan edits: lock or unlock a dinner, list alternatives, swap, and queue a regeneration.

Edits are cheap by design. Nothing here calls the model: prices come from overrides, the
regional cache and the national seed only (`NoProvider`), explanations are templates, and every
solve is bounded (see `plan_edit`). Only a regeneration costs a plan generation, and it runs
in the background as the existing `generate_plan` job.

Safety: the pool is rebuilt from the profile on every call, so a recipe that is no longer
allowed (allergy, diet, dislike, cook time) is never offered and never kept silently: a plan
that still holds one refuses the edit (`plan_outdated`), and a locked one stops a regeneration
(`locked_meal_ineligible`) rather than being dropped. A write is checked against what this
call read (`WeekGuard`) under the database's locks, so an edit that raced another one, a
regeneration, a profile change or a recipe change fails with `plan_stale` and writes nothing.
"""

import asyncio
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from mise.db.pantry import PantryRepo
from mise.db.plans import EDITABLE_STATUSES, EditPlan, PlanEditError, PlanRepo, WeekGuard
from mise.db.prices import PriceRepo
from mise.db.profiles import ProfileRepo
from mise.db.recipes import RecipeRepo
from mise.log import get_logger
from mise.planner.ingredients import UnpricedRecipe, recipe_quantities, supplies_for
from mise.planner.plan_edit import (
    SwapSetup,
    can_feed,
    find_alternatives,
    pinned_recipes,
    ready_plan_for,
    solve_swap,
    swap_setup,
)
from mise.planner.plan_job import MAX_PANTRY_ITEMS, PoolSource, Quoter
from mise.planner.pool import PoolProfile, PoolResult, build_pool
from mise.planner.solver import DAYS, WeekSolution, solve_week
from mise.pricing.provider import IngredientInfo, PriceQuote
from mise.schemas.pantry import PantryItemOut
from mise.schemas.profile import ProfileOut
from mise.schemas.recipes import RecipeOut

log = get_logger("mise.plan_edit")

DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


@dataclass
class EditDeps:
    plans: PlanRepo
    profiles: ProfileRepo
    pool: PoolSource
    recipes: RecipeRepo
    pantry: PantryRepo
    prices: PriceRepo
    quoter: Quoter  # cached prices only: it must never ask the model
    solve: Any = solve_week


@dataclass(frozen=True)
class Alternative:
    recipe: RecipeOut
    solution: WeekSolution
    dependent: tuple[int, RecipeOut] | None


@dataclass(frozen=True)
class Alternatives:
    meal_id: uuid.UUID
    plan_updated_at: datetime
    current_total_cents: int
    items: list[Alternative]


@dataclass
class _Context:
    plan: EditPlan
    profile: ProfileOut
    budget: int
    pool: PoolResult
    details: dict[uuid.UUID, RecipeOut]
    catalog_info: dict[uuid.UUID, IngredientInfo] = field(default_factory=dict)
    quotes: dict[uuid.UUID, PriceQuote] = field(default_factory=dict)
    pantry: dict[uuid.UUID, PantryItemOut] = field(default_factory=dict)
    perishable: frozenset[uuid.UUID] = frozenset()

    def solve_args(self) -> dict[str, Any]:
        return {
            "household_size": self.profile.household_size,
            "budget_cents": self.budget,
            "catalog": self.catalog_info,
            "quotes": self.quotes,
            "pantry": self.pantry,
            "perishable": self.perishable,
            "liked_cuisines": frozenset(self.profile.cuisine_prefs.liked),
        }


def pool_profile(user_id: uuid.UUID, profile: ProfileOut) -> PoolProfile:
    return PoolProfile(
        user_id=user_id,
        allergies=frozenset(profile.allergies),
        diet=frozenset(profile.diet),
        dislikes=frozenset(profile.dislikes),
        max_cook_minutes=profile.max_cook_minutes,
    )


def _editable(plan: EditPlan | None) -> EditPlan:
    if plan is None:
        raise PlanEditError("not_found")
    if plan.status not in EDITABLE_STATUSES or plan.budget_cents is None:
        raise PlanEditError("not_editable")
    if sorted(m.day for m in plan.meals) != list(range(DAYS)):
        raise PlanEditError("not_editable")
    return plan


class PlanEditService:
    def __init__(self, deps: EditDeps) -> None:
        self._d = deps

    # --- lock ---

    async def set_locked(
        self,
        user_id: uuid.UUID,
        plan_id: uuid.UUID,
        meal_id: uuid.UUID,
        locked: bool,
        expected_updated_at: datetime | None,
    ) -> None:
        await self._d.plans.set_locked(user_id, plan_id, meal_id, locked, expected_updated_at)

    # --- regenerate ---

    async def regenerate(
        self, user_id: uuid.UUID, plan_id: uuid.UUID, today: date, limit: int
    ) -> tuple[uuid.UUID, uuid.UUID] | None:
        """Queue a whole-week regeneration: (plan id, job id), or None at the daily limit.

        Before any quota is taken, a locked dinner (or the producer it reuses) that the profile
        no longer allows is refused, since the job could not keep it."""
        d = self._d
        plan = _editable(await d.plans.load_for_edit(user_id, plan_id))
        if not plan.regenerating and (pinned := pinned_recipes(plan.meals)):
            profile = await d.profiles.get(user_id)
            if profile is None:
                raise PlanEditError("not_found", "Profile not found")
            recipes, catalog = await d.pool.load(user_id)
            eligible = {
                e.id for e in build_pool(recipes, pool_profile(user_id, profile), catalog).eligible
            }
            if blocked := sorted(day for day, rid in pinned.items() if rid not in eligible):
                raise PlanEditError("locked_meal_ineligible", _blocked_message(blocked))
        started = await d.plans.start_regenerating(user_id, plan_id, today, limit)
        return None if started is None else (plan_id, started.job_id)

    # --- alternatives and swap ---

    async def alternatives(
        self, user_id: uuid.UUID, plan_id: uuid.UUID, meal_id: uuid.UUID
    ) -> Alternatives:
        ctx = await self._context(user_id, plan_id)
        meal = next((m for m in ctx.plan.meals if m.id == meal_id), None)
        if meal is None:
            raise PlanEditError("not_found")
        if meal.locked:
            raise PlanEditError("meal_locked")
        setup = self._setup(ctx, meal.day)
        solutions = await asyncio.to_thread(
            find_alternatives,
            self._d.solve,
            ctx.pool,
            ctx.details,
            ctx.solve_args(),
            setup,
            meal.recipe_id,
            frozenset(ctx.plan.relaxed_constraints),
        )
        items = []
        for solution in solutions:
            recipe_id = next(m.recipe_id for m in solution.meals if m.day == meal.day)
            dependent = None
            if setup.free_dependent is not None:
                other = next(m for m in solution.meals if m.day == setup.free_dependent)
                dependent = (other.day, ctx.details[other.recipe_id])
            items.append(Alternative(ctx.details[recipe_id], solution, dependent))
        log.info("alternatives_listed", count=len(items))
        return Alternatives(meal_id, ctx.plan.updated_at, ctx.plan.total_est_cents or 0, items)

    async def swap(
        self,
        user_id: uuid.UUID,
        plan_id: uuid.UUID,
        meal_id: uuid.UUID,
        recipe_id: uuid.UUID,
        expected_updated_at: datetime | None,
    ) -> None:
        ctx = await self._context(user_id, plan_id)
        if expected_updated_at is not None and expected_updated_at != ctx.plan.updated_at:
            raise PlanEditError("stale")
        meal = next((m for m in ctx.plan.meals if m.id == meal_id), None)
        if meal is None:
            raise PlanEditError("not_found")
        if meal.locked:
            raise PlanEditError("meal_locked")
        setup = self._setup(ctx, meal.day)
        # A recipe on a dinner that stays is taken. The dinner being swapped, and a leftover
        # dinner that is re-solved with it, give their recipes up (so a producer can be swapped
        # for the recipe its dependent used to be).
        if recipe_id == meal.recipe_id or recipe_id in setup.fixed.values():
            raise PlanEditError("recipe_in_plan")
        if recipe_id in ctx.pool.excluded:
            raise PlanEditError("recipe_not_allowed")
        chosen = ctx.details.get(recipe_id)
        if chosen is None:  # not the caller's recipe (or gone): the same answer either way
            raise PlanEditError("recipe_not_found")
        supplies = supplies_for(ctx.catalog_info, ctx.quotes, ctx.pantry)
        try:
            recipe_quantities(chosen, ctx.profile.household_size, supplies)
        except UnpricedRecipe:
            raise PlanEditError("recipe_unpriced") from None

        if setup.locked_dependent is not None:
            consumer = ctx.details[setup.fixed[setup.locked_dependent]]
            if not can_feed(chosen, consumer, ctx.profile.household_size):
                raise PlanEditError(
                    "locked_dependent",
                    f"The {DAY_NAMES[setup.locked_dependent]} dinner is locked and uses this "
                    "dinner's leftovers. Unlock it first, or pick a recipe that makes the "
                    "same leftovers.",
                )
        solution = await asyncio.to_thread(
            solve_swap,
            self._d.solve,
            ctx.pool,
            ctx.details,
            ctx.solve_args(),
            setup,
            recipe_id,
            frozenset(ctx.plan.relaxed_constraints),
        )
        if solution is None:
            raise PlanEditError("swap_infeasible")
        week = ready_plan_for(
            solution,
            ctx.details,
            ctx.catalog_info,
            ctx.quotes,
            ctx.pantry,
            household_size=ctx.profile.household_size,
            budget_cents=ctx.budget,
        )
        guard = WeekGuard(
            plan=ctx.plan,
            profile_updated_at=ctx.profile.updated_at,
            recipes={m.recipe_id: ctx.details[m.recipe_id].updated_at for m in week.meals},
        )
        await self._d.plans.replace_week(user_id, plan_id, guard, week)
        log.info("meal_swapped", solver=week.solver, relaxed=len(week.relaxed_constraints))

    # --- shared ---

    def _setup(self, ctx: _Context, day: int) -> SwapSetup:
        """The swap's fixed days, which must still be solvable under today's profile and cached
        prices. Otherwise the plan is out of date and a regeneration is the way forward."""
        setup = swap_setup(ctx.plan.meals, day)
        eligible = {e.id for e in ctx.pool.eligible}
        if any(rid not in eligible for rid in setup.fixed.values()):
            raise PlanEditError("plan_outdated")
        supplies = supplies_for(ctx.catalog_info, ctx.quotes, ctx.pantry)
        for rid in setup.fixed.values():
            try:
                recipe_quantities(ctx.details[rid], ctx.profile.household_size, supplies)
            except UnpricedRecipe:
                raise PlanEditError("prices_unavailable") from None
        return setup

    async def _context(self, user_id: uuid.UUID, plan_id: uuid.UUID) -> _Context:
        d = self._d
        plan = _editable(await d.plans.load_for_edit(user_id, plan_id))
        if plan.regenerating:
            raise PlanEditError("regenerating")
        profile = await d.profiles.get(user_id)
        if profile is None:
            raise PlanEditError("not_found", "Profile not found")
        assert plan.budget_cents is not None
        recipes, catalog = await d.pool.load(user_id)
        built = build_pool(recipes, pool_profile(user_id, profile), catalog)
        details: dict[uuid.UUID, RecipeOut] = {}
        for entry in built.eligible:
            detail = await d.recipes.get(user_id, entry.id)
            if detail is not None:  # deleted since the pool was read
                details[entry.id] = detail
        ctx = _Context(
            plan=plan,
            profile=profile,
            budget=plan.budget_cents,
            pool=PoolResult([e for e in built.eligible if e.id in details], built.excluded),
            details=details,
        )
        items = await d.pantry.list_page(user_id, MAX_PANTRY_ITEMS, None)
        ctx.pantry = {item.ingredient_id: item for item in items}
        ids = _ingredient_ids(details.values())
        if ids:
            ctx.catalog_info = dict(await d.prices.get_ingredients(ids))
            quotes = await d.quoter.quote(user_id, ids, (profile.zip or "")[:3] or "000")
            ctx.quotes = {q.ingredient_id: q for q in quotes}
            ctx.perishable = await d.plans.perishable(ids)
        await d.plans.end_read()  # the solve below is CPU-bound and takes seconds
        return ctx


def _ingredient_ids(recipes: Iterable[RecipeOut]) -> list[uuid.UUID]:
    return sorted(
        {
            line.ingredient_id
            for recipe in recipes
            for line in recipe.ingredients
            if line.ingredient_id is not None
        }
    )


def _blocked_message(days: list[int]) -> str:
    names = ", ".join(DAY_NAMES[d] for d in days)
    return (
        f"A locked dinner, or the dinner whose leftovers it uses, no longer fits your profile "
        f"({names}). Unlock it, then regenerate. Your plan is unchanged."
    )
