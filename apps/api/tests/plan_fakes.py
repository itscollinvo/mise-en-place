"""In-memory fakes for the plan tests: plan repo, profile repo, notes LLM, price quoter."""

import asyncio
import uuid
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

from mise.db.plans import (
    EDITABLE_STATUSES,
    EditMeal,
    EditPlan,
    InfeasiblePlan,
    PlanEditError,
    PlanJobRow,
    PlanMealRow,
    PlanRow,
    PlanStart,
    ReadyPlan,
    RegenStart,
    WeekGuard,
)
from mise.llm.client import LLMResult
from mise.pricing.provider import PriceQuote
from mise.schemas.profile import ProfileIn, ProfileOut

NOW = datetime(2026, 1, 1, tzinfo=UTC)
WEEK = date(2026, 11, 30)  # a Monday


def plan_row(**changes: Any) -> PlanRow:
    base: dict[str, Any] = {
        "id": uuid.uuid4(),
        "week_start": WEEK,
        "status": "generating",
        "budget_cents": 20000,
        "total_est_cents": None,
        "solver": None,
        "relaxed_constraints": [],
        "explanation": None,
        "notes_source": None,
        "variety_score": None,
        "infeasible_reason": None,
        "min_feasible_budget_cents": None,
        "feasible_budget_cents": None,
        "job_id": None,
        "job_status": None,
        "created_at": NOW,
        "updated_at": NOW,
        "meals": (),
    }
    return PlanRow(**{**base, **changes})


def meal_row(day: int, **changes: Any) -> PlanMealRow:
    base: dict[str, Any] = {
        "id": uuid.uuid4(),
        "day": day,
        "slot": "dinner",
        "recipe_id": uuid.uuid4(),
        "title": f"Dinner {day}",
        "cuisine": "thai",
        "source_type": "manual",
        "image_path": None,
        "cook_minutes": 30,
        "servings": 2,
        "is_leftover_of": None,
        "leftover_from_day": None,
        "transformation_note": None,
        "est_cost_cents": 500,
        "locked": False,
    }
    return PlanMealRow(**{**base, **changes})


class FakePlanRepo:
    """Both the API's PlanRepo and the job's PlanJobRepo, over a dict."""

    def __init__(self) -> None:
        self.plans: dict[uuid.UUID, tuple[uuid.UUID, PlanRow]] = {}  # id -> (owner, row)
        self.counts: dict[tuple[uuid.UUID, date], int] = {}
        self.titles: list[str] = []
        self.perishable_ids: frozenset[uuid.UUID] = frozenset()
        self.ready: list[ReadyPlan] = []
        self.infeasible: list[InfeasiblePlan] = []
        self.fail_create: Exception | None = None
        self.fail_load: Exception | None = None
        # Plan edits. `jobs` are the regeneration jobs; `between` runs just before an edit's
        # write checks its guard (a test's way to change something after the edit read it).
        self.jobs: list[dict[str, Any]] = []
        self.between: Any = None
        self.regenerated: list[ReadyPlan] = []
        self.reads_ended = 0
        self.replaced: list[ReadyPlan] = []
        self.profile_updated_at: datetime | None = None  # None: not checked
        self.recipe_versions: dict[uuid.UUID, datetime] | None = None  # None: not checked
        self.recipe_titles_by_id: dict[uuid.UUID, tuple[str, str | None]] = {}
        self._clock = 0

    def add(self, owner: uuid.UUID, **changes: Any) -> PlanRow:
        row = plan_row(**changes)
        self.plans[row.id] = (owner, row)
        return row

    # --- API ---

    async def start_generating(
        self, user_id: uuid.UUID, week_start: date, budget_cents: int, day: date, limit: int
    ) -> PlanStart | None:
        for owner, row in self.plans.values():
            if (
                owner == user_id
                and row.week_start == week_start
                and row.status == "generating"
                and row.job_status in ("queued", "running")
                and row.job_id is not None
            ):
                return PlanStart(row.id, row.job_id, created=False)
        used = self.counts.get((user_id, day), 0)
        if used >= limit:
            return None
        self.counts[user_id, day] = used + 1
        try:
            if self.fail_create is not None:
                raise self.fail_create
        except BaseException:
            self.counts[user_id, day] = used  # the real transaction rolls the quota back
            raise
        job_id = uuid.uuid4()
        row = self.add(
            user_id,
            week_start=week_start,
            budget_cents=budget_cents,
            job_id=job_id,
            job_status="queued",
        )
        return PlanStart(row.id, job_id, created=True)

    async def get(self, user_id: uuid.UUID, plan_id: uuid.UUID) -> PlanRow | None:
        found = self.plans.get(plan_id)
        return found[1] if found and found[0] == user_id else None

    async def list_plans(self, user_id: uuid.UUID, week_start: date | None) -> list[PlanRow]:
        rows = [
            row
            for owner, row in self.plans.values()
            if owner == user_id
            and row.status != "archived"
            and (week_start is None or row.week_start == week_start)
        ]
        return sorted(rows, key=lambda r: r.created_at, reverse=True)

    # --- Edits (the real repo's SQL, in memory) ---

    def _tick(self) -> datetime:
        self._clock += 1
        return NOW + timedelta(seconds=self._clock)

    def _inflight(self, plan_id: uuid.UUID) -> dict[str, Any] | None:
        return next(
            (
                j
                for j in self.jobs
                if j["plan_id"] == plan_id and j["status"] in ("queued", "running")
            ),
            None,
        )

    def _editable(self, user_id: uuid.UUID, plan_id: uuid.UUID) -> PlanRow:
        found = self.plans.get(plan_id)
        if found is None or found[0] != user_id:
            raise PlanEditError("not_found")
        if found[1].status not in EDITABLE_STATUSES:
            raise PlanEditError("not_editable")
        return found[1]

    def _put(self, user_id: uuid.UUID, row: PlanRow, **changes: Any) -> PlanRow:
        new = replace(row, **changes)
        self.plans[row.id] = (user_id, new)
        return new

    @staticmethod
    def _edit_meals(row: PlanRow) -> tuple[EditMeal, ...]:
        return tuple(
            EditMeal(
                m.id, m.day, m.recipe_id, m.servings, m.locked, m.is_leftover_of,
                m.leftover_from_day,
            )
            for m in sorted(row.meals, key=lambda m: m.day)
        )  # fmt: skip

    async def load_for_edit(self, user_id: uuid.UUID, plan_id: uuid.UUID) -> EditPlan | None:
        if self.fail_load is not None:
            raise self.fail_load
        found = self.plans.get(plan_id)
        if found is None or found[0] != user_id:
            return None
        row = found[1]
        return EditPlan(
            id=row.id,
            status=row.status,
            week_start=row.week_start,
            budget_cents=row.budget_cents,
            total_est_cents=row.total_est_cents,
            relaxed_constraints=tuple(row.relaxed_constraints),
            updated_at=row.updated_at,
            regenerating=self._inflight(plan_id) is not None,
            meals=self._edit_meals(row),
        )

    async def end_read(self) -> None:
        self.reads_ended += 1

    async def set_locked(
        self,
        user_id: uuid.UUID,
        plan_id: uuid.UUID,
        meal_id: uuid.UUID,
        locked: bool,
        expected_updated_at: datetime | None,
    ) -> None:
        row = self._editable(user_id, plan_id)
        if self._inflight(plan_id) is not None:
            raise PlanEditError("regenerating")
        if expected_updated_at is not None and row.updated_at != expected_updated_at:
            raise PlanEditError("stale")
        meal = next((m for m in row.meals if m.id == meal_id), None)
        if meal is None:
            raise PlanEditError("not_found")
        if meal.locked != locked:
            meals = tuple(replace(m, locked=locked) if m.id == meal_id else m for m in row.meals)
            self._put(user_id, row, meals=meals, updated_at=self._tick(), job_id=None)

    def _check_guard(self, row: PlanRow, guard: WeekGuard) -> None:
        if self.between is not None:
            hook, self.between = self.between, None
            hook()
            row = self.plans[row.id][1]
        if row.updated_at != guard.plan.updated_at:
            raise PlanEditError("stale")
        if [m.identity for m in self._edit_meals(row)] != [m.identity for m in guard.plan.meals]:
            raise PlanEditError("stale")
        if (
            guard.profile_updated_at is not None
            and self.profile_updated_at is not None
            and guard.profile_updated_at != self.profile_updated_at
        ):
            raise PlanEditError("stale")
        if self.recipe_versions is not None and {
            r: v for r, v in self.recipe_versions.items() if r in guard.recipes
        } != dict(guard.recipes):
            raise PlanEditError("stale")

    def _write_week(
        self, user_id: uuid.UUID, row: PlanRow, guard: WeekGuard, plan: ReadyPlan, keep_job: bool
    ) -> None:
        ids = {m.day: m.id for m in row.meals}
        old = {m.day: m for m in row.meals}
        meals = []
        for w in sorted(plan.meals, key=lambda m: m.day):
            title, cuisine = self.recipe_titles_by_id.get(
                w.recipe_id, (old[w.day].title, old[w.day].cuisine)
            )
            meals.append(
                replace(
                    old[w.day],
                    recipe_id=w.recipe_id,
                    title=title,
                    cuisine=cuisine,
                    servings=w.servings,
                    is_leftover_of=(
                        None if w.leftover_from_day is None else ids[w.leftover_from_day]
                    ),
                    leftover_from_day=w.leftover_from_day,
                    transformation_note=w.transformation_note,
                    est_cost_cents=w.est_cost_cents,
                )
            )
        self._put(
            user_id,
            row,
            meals=tuple(meals),
            total_est_cents=plan.total_est_cents,
            solver=plan.solver,
            relaxed_constraints=list(plan.relaxed_constraints),
            explanation=plan.explanation,
            notes_source=plan.notes_source,
            variety_score=plan.variety_score,
            updated_at=self._tick(),
            **({} if keep_job else {"job_id": None}),
        )

    async def replace_week(
        self, user_id: uuid.UUID, plan_id: uuid.UUID, guard: WeekGuard, plan: ReadyPlan
    ) -> None:
        row = self._editable(user_id, plan_id)
        if self._inflight(plan_id) is not None:
            raise PlanEditError("regenerating")
        self._check_guard(row, guard)
        self._write_week(user_id, self.plans[plan_id][1], guard, plan, keep_job=False)
        self.replaced.append(plan)

    async def save_regenerated(
        self, plan_id: uuid.UUID, user_id: uuid.UUID, guard: WeekGuard, plan: ReadyPlan
    ) -> None:
        row = self._editable(user_id, plan_id)
        self._check_guard(row, guard)
        self._write_week(user_id, self.plans[plan_id][1], guard, plan, keep_job=True)
        self.regenerated.append(plan)

    async def start_regenerating(
        self, user_id: uuid.UUID, plan_id: uuid.UUID, day: date, limit: int
    ) -> RegenStart | None:
        row = self._editable(user_id, plan_id)
        if (job := self._inflight(plan_id)) is not None:
            return RegenStart(job["id"], created=False)
        used = self.counts.get((user_id, day), 0)
        if used >= limit:
            return None
        self.counts[user_id, day] = used + 1
        job = {
            "id": uuid.uuid4(),
            "plan_id": plan_id,
            "user_id": user_id,
            "status": "queued",
            "payload": {
                "plan_id": str(plan_id),
                "mode": "regenerate",
                "base": row.updated_at.isoformat(),
            },
        }
        self.jobs.append(job)
        self._put(user_id, row, job_id=job["id"], job_status="queued", job_mode="regenerate")
        return RegenStart(job["id"], created=True)

    def finish_job(self, job_id: uuid.UUID, status: str, outcome: str | None = None) -> None:
        """What the worker does when a regeneration job ends."""
        job = next(j for j in self.jobs if j["id"] == job_id)
        job["status"] = status
        for owner, row in list(self.plans.values()):
            if row.job_id == job_id:
                self._put(owner, row, job_status=status, job_outcome=outcome)

    # --- Job ---

    async def load_for_job(self, plan_id: uuid.UUID, user_id: uuid.UUID) -> PlanJobRow | None:
        if self.fail_load is not None:
            raise self.fail_load
        found = self.plans.get(plan_id)
        if found is None or found[0] != user_id:
            return None
        row = found[1]
        return PlanJobRow(row.status, row.week_start, row.budget_cents)

    async def recipe_titles(self, user_id: uuid.UUID) -> list[str]:
        return list(self.titles)

    async def perishable(self, ingredient_ids: Any) -> frozenset[uuid.UUID]:
        return self.perishable_ids & frozenset(ingredient_ids)

    async def save_ready(self, plan_id: uuid.UUID, user_id: uuid.UUID, plan: ReadyPlan) -> bool:
        owner, row = self.plans[plan_id]
        if row.status != "generating":
            return False
        self.ready.append(plan)
        self.plans[plan_id] = (owner, replace(row, status="ready"))
        return True

    async def save_infeasible(
        self, plan_id: uuid.UUID, user_id: uuid.UUID, plan: InfeasiblePlan
    ) -> bool:
        owner, row = self.plans[plan_id]
        if row.status != "generating":
            return False
        self.infeasible.append(plan)
        self.plans[plan_id] = (owner, replace(row, status="infeasible"))
        return True


class FakeProfileRepo:
    def __init__(self, profile: ProfileIn | None = None) -> None:
        self.profile = profile

    async def get(self, user_id: uuid.UUID) -> ProfileOut | None:
        if self.profile is None:
            return None
        return ProfileOut(
            **self.profile.model_dump(),
            id=user_id,
            onboarded_at=NOW,
            created_at=NOW,
            updated_at=NOW,
        )

    async def upsert(self, user_id: uuid.UUID, data: ProfileIn) -> ProfileOut:
        self.profile = data
        out = await self.get(user_id)
        assert out is not None
        return out


class FakeNotesLLM:
    """Answers every call with `data`, or raises `error`, optionally after sleeping."""

    def __init__(
        self, data: dict[str, Any] | None = None, error: Exception | None = None, delay: float = 0
    ) -> None:
        self.data = data or {}
        self.error = error
        self.delay = delay
        self.calls: list[dict[str, Any]] = []

    async def call(self, **kwargs: Any) -> LLMResult:
        self.calls.append(kwargs)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return LLMResult(self.data, 50, 50)


class FakeQuoter:
    """Returns the canned quotes for the asked ingredients and remembers each ask."""

    def __init__(self, quotes: Sequence[PriceQuote]) -> None:
        self.quotes = {q.ingredient_id: q for q in quotes}
        self.asked: list[list[uuid.UUID]] = []

    async def quote(
        self, user_id: uuid.UUID, ingredient_ids: Sequence[uuid.UUID], zip3: str
    ) -> list[PriceQuote]:
        self.asked.append(list(ingredient_ids))
        return [self.quotes[i] for i in ingredient_ids if i in self.quotes]
