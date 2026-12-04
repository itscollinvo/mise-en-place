"""A plan-edit harness: fakes for every dependency of `PlanEditService` and a seeded ready plan.

The library is twelve recipes of 250 g flour each (the solver's helpers in test_planner_solver):
cuisine `i % 4` (american, mexican, thai, italian), primary flavor and texture `i % 3`. Recipes 0
and 8 make "dough" leftovers and recipe 1 uses them. The plan is recipes 0..6 on days 0..6, with
day 1 reusing day 0's leftovers. Ten recipes fit a week, so there is room to swap.
"""

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any

from mise.db.plans import PlanMealRow, PlanRow
from mise.planner.diet import CatalogIngredient
from mise.planner.edit_service import EditDeps, PlanEditService
from mise.planner.pool import PoolRecipe
from mise.schemas.profile import ProfileIn
from mise.schemas.recipes import RecipeOut
from pantry_fakes import FakePantryRepo
from plan_fakes import FakePlanRepo, FakeProfileRepo, FakeQuoter, meal_row
from price_fakes import FakePriceRepo, ing
from recipe_fakes import FakeRecipeRepo
from test_planner_solver import FLOUR, OIL, line, quote, recipe

USER = uuid.UUID("11111111-1111-1111-1111-111111111111")
OTHER = uuid.UUID("22222222-2222-2222-2222-222222222222")
PEANUT = uuid.UUID(int=50)
CATALOG = {
    FLOUR: CatalogIngredient(FLOUR, "flour", "pantry_dry", frozenset()),
    OIL: CatalogIngredient(OIL, "oil", "pantry_dry", frozenset()),
    PEANUT: CatalogIngredient(PEANUT, "peanut", "pantry_dry", frozenset({"peanut"})),
}
DOUGH = {"yields_leftovers": True, "leftover_servings": 2, "leftover_base_tag": "dough"}


class CatalogPool:
    """The planner's pool source over the fake recipe repo, with a catalog that has allergens."""

    def __init__(self, repo: FakeRecipeRepo) -> None:
        self.repo = repo

    async def load(self, user_id: uuid.UUID) -> Any:
        rows = [r for owner, r in self.repo.rows.values() if owner == user_id]
        pool = [
            PoolRecipe(r.id, user_id, r.cook_minutes, tuple(i.ingredient_id for i in r.ingredients))
            for r in rows
        ]
        return pool, dict(CATALOG)

    async def catalog(self, ids: Any) -> Any:
        return {i: c for i, c in CATALOG.items() if i in set(ids)}


def make_library(n: int = 12, **changes: dict[str, Any]) -> list[RecipeOut]:
    """`changes` maps "r<i>" to the fields to set on recipe i (`ingredients` replaces the lines)."""
    recipes = []
    for i in range(n):
        extra = dict(changes.get(f"r{i}", {}))
        base: dict[str, Any] = {}
        if i in (0, 8):
            base.update(DOUGH)
        if i == 1:
            base["consumes_leftover_tag"] = "dough"
        lines = extra.pop("ingredients", [line(FLOUR, "250")])
        recipes.append(recipe(i, ingredients=lines, **{**base, **extra}))
    return recipes


@dataclass
class Edit:
    service: PlanEditService
    plans: FakePlanRepo
    recipes: FakeRecipeRepo
    quoter: FakeQuoter
    profiles: FakeProfileRepo
    plan_id: uuid.UUID
    library: list[RecipeOut]

    def row(self, owner: uuid.UUID = USER) -> PlanRow:
        found = self.plans.plans[self.plan_id]
        assert found[0] == owner
        return found[1]

    def meal(self, day: int) -> PlanMealRow:
        return next(m for m in self.row().meals if m.day == day)

    def recipe_ids(self) -> list[uuid.UUID]:
        return [m.recipe_id for m in sorted(self.row().meals, key=lambda m: m.day)]

    def run(self, call: Awaitable[Any]) -> Any:
        return asyncio.run(_await(call))


async def _await(call: Awaitable[Any]) -> Any:
    return await call


def make_edit(
    *,
    library: list[RecipeOut] | None = None,
    budget: int = 20000,
    locked: tuple[int, ...] = (),
    relaxed: tuple[str, ...] = (),
    link: bool = True,
    status: str = "ready",
    profile: ProfileIn | None = None,
    priced: tuple[uuid.UUID, ...] = (FLOUR, PEANUT),
    solve: Callable[..., Any] | None = None,
    total: int = 1300,
) -> Edit:
    library = library if library is not None else make_library()
    repo = FakeRecipeRepo()
    for r in library:
        repo.rows[r.id] = (USER, r)
    other_recipe = recipe(900, ingredients=[line(FLOUR, "250")])
    repo.rows[other_recipe.id] = (OTHER, other_recipe)  # someone else's recipe

    plans = FakePlanRepo()
    plans.recipe_titles_by_id = {r.id: (r.title, r.cuisine) for r in library}
    plans.perishable_ids = frozenset()
    plan = plans.add(USER, status=status, budget_cents=budget, total_est_cents=total)
    meals: list[PlanMealRow] = []
    for day in range(7):
        r = library[day]
        meals.append(
            meal_row(
                day,
                recipe_id=r.id,
                title=r.title,
                cuisine=r.cuisine,
                servings=4 if (link and day == 0) else 2,
                locked=day in locked,
                est_cost_cents=100,
            )
        )
    if link:
        linked = replace(
            meals[1],
            is_leftover_of=meals[0].id,
            leftover_from_day=0,
            transformation_note="Old model note.",
        )
        meals[1] = linked
    plans.plans[plan.id] = (
        USER,
        replace(
            plan,
            meals=tuple(meals),
            relaxed_constraints=list(relaxed),
            explanation="Old model explanation.",
            notes_source="llm",
            solver="cpsat",
            job_id=None,
        ),
    )
    quoter = FakeQuoter([quote(i, price=500) for i in priced])
    profiles = FakeProfileRepo(profile or ProfileIn(household_size=2, zip="10001"))
    deps = EditDeps(
        plans=plans,
        profiles=profiles,
        pool=CatalogPool(repo),
        recipes=repo,
        pantry=FakePantryRepo({}),
        prices=FakePriceRepo(
            [
                ing(FLOUR.int, "flour", package_size=Decimal(1000), package_unit="g"),
                ing(OIL.int, "oil", package_size=Decimal(1000), package_unit="g"),
                ing(PEANUT.int, "peanut", package_size=Decimal(1000), package_unit="g"),
            ]
        ),
        quoter=quoter,
    )
    if solve is not None:
        deps.solve = solve
    return Edit(PlanEditService(deps), plans, repo, quoter, profiles, plan.id, library)
