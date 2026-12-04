"""Start a plan job and read plans back. The owner always comes from the verified JWT.

Plan generation is a `generate_plan` job (SSD 4.5). `POST /plans` answers 202 at once; the client
polls `GET /plans/{id}` until the status leaves `generating`.

Edits (SSD 6.7, JYR-33) change a ready plan in place: lock or unlock a dinner, list up to three
alternatives, swap, and regenerate the whole week in the background (`generate_plan` job in
`regenerate` mode; it counts toward the daily plan limit, and the plan is kept if it fails). Lock,
alternatives and swap never call the model. Each edit answers 409 with a specific code when it
cannot be applied; see `_REFUSALS`.
"""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from mise.auth import current_user
from mise.config import get_settings
from mise.db.pantry import SqlPantryRepo
from mise.db.planner_pool import SqlPoolRepo
from mise.db.plans import PlanEditError, PlanRepo, SqlPlanRepo, get_plan_repo
from mise.db.prices import SqlPriceRepo
from mise.db.profiles import ProfileRepo, SqlProfileRepo, get_profile_repo
from mise.db.recipes import SqlRecipeRepo
from mise.db.session import get_session
from mise.errors import ApiError
from mise.log import get_logger
from mise.planner.edit_service import Alternatives, EditDeps, PlanEditService
from mise.pricing.provider import NoProvider
from mise.pricing.service import PriceService
from mise.schemas.plans import (
    AlternativeDependent,
    AlternativeOut,
    AlternativesOut,
    MealLockIn,
    PlanAccepted,
    PlanCreate,
    PlanOut,
    PlanSummary,
    RegenerateAccepted,
    SwapIn,
    plan_out,
    plan_summary,
    week_start_error,
)

router = APIRouter(prefix="/v1", tags=["plans"])
log = get_logger("mise.plans")

UserId = Annotated[str, Depends(current_user)]
Plans = Annotated[PlanRepo, Depends(get_plan_repo)]
Profiles = Annotated[ProfileRepo, Depends(get_profile_repo)]


def get_edit_service(session: Annotated[AsyncSession, Depends(get_session)]) -> PlanEditService:
    prices = SqlPriceRepo(session)
    return PlanEditService(
        EditDeps(
            plans=SqlPlanRepo(session),
            profiles=SqlProfileRepo(session),
            pool=SqlPoolRepo(session),
            recipes=SqlRecipeRepo(session),
            pantry=SqlPantryRepo(session),
            prices=prices,
            # Edits never ask the model for a price: cache, overrides and the seed only.
            quoter=PriceService(prices, NoProvider()),
        )
    )


Edits = Annotated[PlanEditService, Depends(get_edit_service)]

# PlanEditError code -> (status, API error code, message). The message is shown to the user.
_REFUSALS: dict[str, tuple[int, str, str]] = {
    "not_found": (404, "not_found", "Plan or dinner not found"),
    "not_editable": (409, "plan_not_editable", "Only a ready plan can be edited."),
    "regenerating": (
        409,
        "plan_regenerating",
        "This plan is being rebuilt. Wait for it to finish, then try again.",
    ),
    "stale": (409, "plan_stale", "This plan changed. Reload it and try again."),
    "meal_locked": (409, "meal_locked", "This dinner is locked. Unlock it first."),
    "recipe_in_plan": (409, "recipe_in_plan", "That recipe is already in this week's plan."),
    "recipe_not_allowed": (
        409,
        "recipe_not_allowed",
        "That recipe doesn't fit your allergies, diet, dislikes or cook time.",
    ),
    "recipe_not_found": (404, "recipe_not_found", "Recipe not found"),
    "recipe_unpriced": (
        409,
        "recipe_unpriced",
        "We don't have prices for that recipe yet, so we can't fit it to your budget.",
    ),
    "locked_dependent": (409, "locked_dependent", "A locked dinner depends on this one."),
    "swap_infeasible": (
        409,
        "swap_infeasible",
        "That recipe doesn't fit this week within your budget and variety rules.",
    ),
    "plan_outdated": (
        409,
        "plan_outdated",
        "Some dinners no longer fit your profile or recipes. Regenerate the plan.",
    ),
    "prices_unavailable": (
        409,
        "prices_unavailable",
        "Prices for this plan are out of date. Regenerate the plan to refresh them.",
    ),
    "locked_meal_ineligible": (
        409,
        "locked_meal_ineligible",
        "A locked dinner no longer fits your profile. Unlock it, then regenerate.",
    ),
}


@contextmanager
def _refusals() -> Iterator[None]:
    try:
        yield
    except PlanEditError as exc:
        status, code, message = _REFUSALS[exc.code]
        raise ApiError(status, code, exc.message or message) from None


def _uid(user_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(user_id)
    except ValueError:
        raise ApiError(401, "unauthorized", "Invalid token subject") from None


@router.post("/plans", operation_id="createPlan", status_code=202)
async def create_plan(
    body: PlanCreate, user_id: UserId, plans: Plans, profiles: Profiles
) -> PlanAccepted:
    uid = _uid(user_id)
    now = datetime.now(UTC)
    if (problem := week_start_error(body.week_start, now.date())) is not None:
        raise ApiError(422, "invalid_week_start", problem)
    profile = await profiles.get(uid)
    if profile is None:
        raise ApiError(404, "not_found", "Profile not found")
    budget = body.budget_cents or profile.weekly_budget_cents
    if budget is None:
        raise ApiError(
            409, "profile_incomplete", "Set a weekly budget in your profile or send budget_cents."
        )

    # One transaction: lock the user, return a plan still being built for this week as is (even
    # if budget_cents differs, and without using the limit), else take quota and insert plan+job.
    limit = get_settings().PLAN_GENERATIONS_PER_DAY
    started = await plans.start_generating(uid, body.week_start, budget, now.date(), limit)
    if started is None:
        raise ApiError(
            429, "rate_limited", f"Daily plan limit of {limit} reached. Try again tomorrow."
        )
    if started.created:
        log.info("plan_enqueued")
    return PlanAccepted(plan_id=started.plan_id, job_id=started.job_id, status="generating")


@router.get("/plans/{plan_id}", operation_id="getPlan")
async def get_plan(plan_id: uuid.UUID, user_id: UserId, plans: Plans) -> PlanOut:
    row = await plans.get(_uid(user_id), plan_id)
    if row is None:
        raise ApiError(404, "not_found", "Plan not found")
    return plan_out(row)


@router.get("/plans", operation_id="listPlans")
async def list_plans(
    user_id: UserId, plans: Plans, week_start: date | None = None
) -> list[PlanSummary]:
    rows = await plans.list_plans(_uid(user_id), week_start)
    return [plan_summary(r) for r in rows]


async def _read(plans: PlanRepo, uid: uuid.UUID, plan_id: uuid.UUID) -> PlanOut:
    row = await plans.get(uid, plan_id)
    if row is None:
        raise ApiError(404, "not_found", "Plan not found")
    return plan_out(row)


@router.patch("/plans/{plan_id}/meals/{meal_id}", operation_id="updatePlanMeal")
async def update_meal(
    plan_id: uuid.UUID,
    meal_id: uuid.UUID,
    body: MealLockIn,
    user_id: UserId,
    plans: Plans,
    edits: Edits,
) -> PlanOut:
    """Lock or unlock a dinner. A locked dinner is kept by regeneration and cannot be swapped."""
    uid = _uid(user_id)
    with _refusals():
        await edits.set_locked(uid, plan_id, meal_id, body.locked, body.expected_updated_at)
    return await _read(plans, uid, plan_id)


def _alternatives_out(found: Alternatives) -> AlternativesOut:
    items = []
    for item in found.items:
        recipe = item.recipe
        total = item.solution.total_cost_cents
        assert total is not None
        dependent = None
        if item.dependent is not None:
            day, other = item.dependent
            dependent = AlternativeDependent(day=day, recipe_id=other.id, title=other.title)
        items.append(
            AlternativeOut(
                recipe_id=recipe.id,
                title=recipe.title,
                cuisine=recipe.cuisine,
                source_type=recipe.source_type,
                image_path=recipe.image_path,
                cook_minutes=recipe.cook_minutes,
                total_est_cents=total,
                cost_delta_cents=total - found.current_total_cents,
                relaxed_constraints=[c.value for c in item.solution.relaxed_constraints],
                dependent=dependent,
            )
        )
    return AlternativesOut(
        meal_id=found.meal_id, plan_updated_at=found.plan_updated_at, alternatives=items
    )


@router.get("/plans/{plan_id}/meals/{meal_id}/alternatives", operation_id="listMealAlternatives")
async def list_alternatives(
    plan_id: uuid.UUID, meal_id: uuid.UUID, user_id: UserId, edits: Edits
) -> AlternativesOut:
    """Up to three recipes that can replace this dinner and keep the week within budget and
    rules, best first. Uses cached prices and no model call; the answer may be empty."""
    with _refusals():
        return _alternatives_out(await edits.alternatives(_uid(user_id), plan_id, meal_id))


@router.post("/plans/{plan_id}/meals/{meal_id}/swap", operation_id="swapPlanMeal")
async def swap_meal(
    plan_id: uuid.UUID,
    meal_id: uuid.UUID,
    body: SwapIn,
    user_id: UserId,
    plans: Plans,
    edits: Edits,
) -> PlanOut:
    """Replace this dinner. An unlocked leftover dinner that depended on it is re-solved, and the
    plan's costs and explanation are recomputed; the other dinners stay."""
    uid = _uid(user_id)
    with _refusals():
        await edits.swap(uid, plan_id, meal_id, body.recipe_id, body.expected_updated_at)
    return await _read(plans, uid, plan_id)


@router.post("/plans/{plan_id}/regenerate", operation_id="regeneratePlan", status_code=202)
async def regenerate_plan(plan_id: uuid.UUID, user_id: UserId, edits: Edits) -> RegenerateAccepted:
    """Rebuild the whole week in the background, keeping the locked dinners. Counts toward the
    daily plan limit; a rebuild already queued or running is returned as is and costs nothing.
    If the rebuild fails or finds no week, the current plan stays and `regeneration` says why."""
    uid = _uid(user_id)
    limit = get_settings().PLAN_GENERATIONS_PER_DAY
    with _refusals():
        started = await edits.regenerate(uid, plan_id, datetime.now(UTC).date(), limit)
    if started is None:
        raise ApiError(
            429, "rate_limited", f"Daily plan limit of {limit} reached. Try again tomorrow."
        )
    return RegenerateAccepted(plan_id=started[0], job_id=started[1], status="regenerating")
