"""Start a plan job and read plans back. The owner always comes from the verified JWT.

Plan generation is a `generate_plan` job (SSD 4.5). `POST /plans` answers 202 at once; the client
polls `GET /plans/{id}` until the status leaves `generating`.
"""

import uuid
from datetime import UTC, date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends

from mise.auth import current_user
from mise.config import get_settings
from mise.db.plans import PlanRepo, get_plan_repo
from mise.db.profiles import ProfileRepo, get_profile_repo
from mise.errors import ApiError
from mise.log import get_logger
from mise.schemas.plans import (
    PlanAccepted,
    PlanCreate,
    PlanOut,
    PlanSummary,
    plan_out,
    plan_summary,
    week_start_error,
)

router = APIRouter(prefix="/v1", tags=["plans"])
log = get_logger("mise.plans")

UserId = Annotated[str, Depends(current_user)]
Plans = Annotated[PlanRepo, Depends(get_plan_repo)]
Profiles = Annotated[ProfileRepo, Depends(get_profile_repo)]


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
