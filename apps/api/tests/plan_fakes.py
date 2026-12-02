"""In-memory fakes for the plan tests: plan repo, profile repo, notes LLM, price quoter."""

import asyncio
import uuid
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, date, datetime
from typing import Any

from mise.db.plans import (
    InfeasiblePlan,
    PlanJobRow,
    PlanMealRow,
    PlanRow,
    ReadyPlan,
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

    def add(self, owner: uuid.UUID, **changes: Any) -> PlanRow:
        row = plan_row(**changes)
        self.plans[row.id] = (owner, row)
        return row

    # --- API ---

    async def find_inflight(
        self, user_id: uuid.UUID, week_start: date
    ) -> tuple[uuid.UUID, uuid.UUID] | None:
        for owner, row in self.plans.values():
            if (
                owner == user_id
                and row.week_start == week_start
                and row.status == "generating"
                and row.job_status in ("queued", "running")
                and row.job_id is not None
            ):
                return row.id, row.job_id
        return None

    async def try_consume_generation(self, user_id: uuid.UUID, day: date, limit: int) -> bool:
        used = self.counts.get((user_id, day), 0)
        if used >= limit:
            return False
        self.counts[user_id, day] = used + 1
        return True

    async def refund_generation(self, user_id: uuid.UUID, day: date) -> None:
        self.counts[user_id, day] = max(self.counts.get((user_id, day), 0) - 1, 0)

    async def create_generating(
        self, user_id: uuid.UUID, week_start: date, budget_cents: int
    ) -> tuple[uuid.UUID, uuid.UUID]:
        if self.fail_create is not None:
            raise self.fail_create
        job_id = uuid.uuid4()
        row = self.add(
            user_id,
            week_start=week_start,
            budget_cents=budget_cents,
            job_id=job_id,
            job_status="queued",
        )
        return row.id, job_id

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
