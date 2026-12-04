"""Plan request and response schemas (SSD 7). Money is integer cents.

`failed` is not a stored status: a plan whose job failed is still `generating` in the database,
and the read path reports it as `failed` (see `plan_status`).

A ready plan can be edited in place (JYR-33): lock or unlock a dinner, list alternatives, swap,
or regenerate the week in the background. A regeneration never replaces the plan on failure:
the plan stays as it was and `regeneration` says what happened.
"""

import uuid
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from mise.db.plans import PlanMealRow, PlanRow

PlanStatus = Literal["generating", "ready", "active", "archived", "infeasible", "failed"]
InfeasibleReason = Literal["too_few_recipes", "over_budget", "no_solution"]
NotesSource = Literal["llm", "template"]
RegenerationStatus = Literal[
    "running", "applied", "infeasible", "locked_ineligible", "stale", "failed"
]

PLAN_FAILED_CODE = "PLAN_FAILED"
PLAN_FAILED_MESSAGE = "We couldn't build this plan. Try again."
WEEKS_AHEAD = 8


def week_start_error(week_start: date, today: date) -> str | None:
    """Why `week_start` is not an allowed plan week, or None. Weeks start on Monday (UTC)."""
    if week_start.weekday() != 0:
        return "week_start must be a Monday"
    this_monday = today - timedelta(days=today.weekday())
    if (
        not this_monday - timedelta(weeks=1)
        <= week_start
        <= this_monday + timedelta(weeks=WEEKS_AHEAD)
    ):
        return f"week_start must be between last week and {WEEKS_AHEAD} weeks ahead"
    return None


class PlanCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    week_start: date
    # Overrides the profile's weekly budget for this plan only.
    budget_cents: int | None = Field(default=None, gt=0, le=10_000_000)


class PlanAccepted(BaseModel):
    plan_id: uuid.UUID
    job_id: uuid.UUID
    status: Literal["generating"]


class PlanMealOut(BaseModel):
    id: uuid.UUID
    day: int  # 0 = Monday ... 6 = Sunday
    slot: str
    recipe_id: uuid.UUID
    title: str
    cuisine: str | None
    source_type: str
    image_path: str | None
    cook_minutes: int | None
    servings: int | None
    is_leftover_of: uuid.UUID | None
    leftover_from_day: int | None
    transformation_note: str | None
    est_cost_cents: int | None
    locked: bool


class RegenerationOut(BaseModel):
    """The last whole-week regeneration of a ready plan, until the next edit clears it.
    Everything but `running` and `applied` means the plan was left unchanged."""

    job_id: uuid.UUID
    status: RegenerationStatus
    message: str | None


class PlanSummary(BaseModel):
    id: uuid.UUID
    week_start: date
    status: PlanStatus
    budget_cents: int | None
    total_est_cents: int | None
    solver: str | None
    relaxed_constraints: list[str]
    explanation: str | None
    notes_source: NotesSource | None
    variety_score: float | None
    infeasible_reason: InfeasibleReason | None
    min_feasible_budget_cents: int | None
    feasible_budget_cents: int | None
    error_code: str | None
    error: str | None
    created_at: datetime
    # The plan's version: it changes on every edit. Send it back as `expected_updated_at` to
    # make an edit fail with 409 `plan_stale` if the plan changed since it was read.
    updated_at: datetime
    regeneration: RegenerationOut | None = None


class PlanOut(PlanSummary):
    meals: list[PlanMealOut]


class MealLockIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    locked: bool
    expected_updated_at: datetime | None = None


class SwapIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recipe_id: uuid.UUID
    expected_updated_at: datetime | None = None


class AlternativeDependent(BaseModel):
    """The dinner after the swapped one, when it reused the swapped dinner's leftovers and was
    not locked: it is re-solved together with the swap. This is the best week found while listing;
    the swap solves again and may pick an equally good different dinner here."""

    day: int
    recipe_id: uuid.UUID
    title: str


class AlternativeOut(BaseModel):
    recipe_id: uuid.UUID
    title: str
    cuisine: str | None
    source_type: str
    image_path: str | None
    cook_minutes: int | None
    total_est_cents: int  # the whole plan's estimate after this swap
    cost_delta_cents: int  # total_est_cents minus the plan's current estimate
    relaxed_constraints: list[str]
    dependent: AlternativeDependent | None


class AlternativesOut(BaseModel):
    meal_id: uuid.UUID
    plan_updated_at: datetime  # the version these were computed from
    alternatives: list[AlternativeOut]  # up to three, best first; empty when none fit


class RegenerateAccepted(BaseModel):
    plan_id: uuid.UUID
    job_id: uuid.UUID
    status: Literal["regenerating"]


REGENERATION_MESSAGES: dict[str, str | None] = {
    "running": None,
    "applied": None,
    "infeasible": (
        "We couldn't build a new week within your budget and rules. Your plan is unchanged."
    ),
    "locked_ineligible": (
        "A locked dinner no longer fits your profile or can't be priced. "
        "Unlock it and try again. Your plan is unchanged."
    ),
    "stale": "Your plan or profile changed while we rebuilt it, so we kept the plan as it was.",
    "failed": "We couldn't rebuild this plan. Your plan is unchanged.",
}


_JOB_OUTCOMES = frozenset({"applied", "infeasible", "locked_ineligible", "stale"})


def regeneration_out(row: "PlanRow") -> RegenerationOut | None:
    if row.job_mode != "regenerate" or row.job_id is None or row.status not in ("ready", "active"):
        return None
    status: RegenerationStatus
    if row.job_status in ("queued", "running"):
        status = "running"
    elif row.job_status in ("failed", "cancelled"):
        status = "failed"
    elif row.job_status == "succeeded":
        outcome = row.job_outcome
        status = outcome if outcome in _JOB_OUTCOMES else "applied"  # type: ignore[assignment]
    else:
        return None
    return RegenerationOut(job_id=row.job_id, status=status, message=REGENERATION_MESSAGES[status])


def plan_status(row: "PlanRow") -> PlanStatus:
    """The stored status, except that a `generating` plan whose job failed (or is gone) is
    `failed`. Nothing else rewrites the plan when its job dies, so this is derived on read."""
    if row.status == "generating" and (
        row.job_id is None or row.job_status in ("failed", "cancelled")
    ):
        return "failed"
    status: PlanStatus = row.status  # type: ignore[assignment]
    return status


def _meal_out(meal: "PlanMealRow") -> PlanMealOut:
    return PlanMealOut(**meal.__dict__)


def plan_summary_fields(row: "PlanRow") -> dict[str, object]:
    status = plan_status(row)
    failed = status == "failed"
    return {
        "id": row.id,
        "week_start": row.week_start,
        "status": status,
        "budget_cents": row.budget_cents,
        "total_est_cents": row.total_est_cents,
        "solver": row.solver,
        "relaxed_constraints": list(row.relaxed_constraints),
        "explanation": row.explanation,
        "notes_source": row.notes_source,
        "variety_score": row.variety_score,
        "infeasible_reason": row.infeasible_reason,
        "min_feasible_budget_cents": row.min_feasible_budget_cents,
        "feasible_budget_cents": row.feasible_budget_cents,
        # Never expose the raw job error: it can hold internals.
        "error_code": PLAN_FAILED_CODE if failed else None,
        "error": PLAN_FAILED_MESSAGE if failed else None,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "regeneration": regeneration_out(row),
    }


def plan_summary(row: "PlanRow") -> PlanSummary:
    return PlanSummary.model_validate(plan_summary_fields(row))


def plan_out(row: "PlanRow") -> PlanOut:
    return PlanOut.model_validate(
        {**plan_summary_fields(row), "meals": [_meal_out(m) for m in row.meals]}
    )
