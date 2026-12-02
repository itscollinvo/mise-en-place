"""Plan persistence. The API and worker use the service role (RLS does not apply), so every
query filters on the owner's user_id.

A plan is created `generating` together with its `generate_plan` job in one transaction. The
worker later fills it in one transaction (`save_ready` / `save_infeasible`). Callers commit,
except where noted (the quota methods commit like the import quota does).
"""

import json
import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Annotated, Any, Protocol

from fastapi import Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from mise.db.session import get_session

KIND = "generate_plan"
PERISHABLE_DAYS = 7


@dataclass(frozen=True)
class PlanMealRow:
    id: uuid.UUID
    day: int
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


@dataclass(frozen=True)
class PlanRow:
    id: uuid.UUID
    week_start: date
    status: str
    budget_cents: int | None
    total_est_cents: int | None
    solver: str | None
    relaxed_constraints: list[str]
    explanation: str | None
    notes_source: str | None
    variety_score: float | None
    infeasible_reason: str | None
    min_feasible_budget_cents: int | None
    feasible_budget_cents: int | None
    job_id: uuid.UUID | None
    job_status: str | None
    created_at: datetime
    updated_at: datetime
    meals: tuple[PlanMealRow, ...] = field(default=())


@dataclass(frozen=True)
class PlanJobRow:
    status: str
    week_start: date
    budget_cents: int | None


@dataclass(frozen=True)
class PlanMealWrite:
    day: int
    recipe_id: uuid.UUID
    servings: int
    leftover_from_day: int | None
    transformation_note: str | None
    est_cost_cents: int | None


@dataclass(frozen=True)
class ReadyPlan:
    meals: Sequence[PlanMealWrite]
    total_est_cents: int
    solver: str
    relaxed_constraints: Sequence[str]
    explanation: str
    notes_source: str
    variety_score: float


@dataclass(frozen=True)
class InfeasiblePlan:
    reason: str
    min_feasible_budget_cents: int | None
    feasible_budget_cents: int | None
    relaxed_constraints: Sequence[str]
    solver: str | None
    explanation: str


@dataclass(frozen=True)
class PlanStart:
    plan_id: uuid.UUID
    job_id: uuid.UUID
    created: bool  # False when an in-flight plan was returned


class PlanRepo(Protocol):
    """What the API needs."""

    async def start_generating(
        self, user_id: uuid.UUID, week_start: date, budget_cents: int, day: date, limit: int
    ) -> PlanStart | None:
        """Start a plan job for the week, in one transaction that is committed here.

        The user's profile row is locked first, so concurrent calls for one user run one at a
        time. A plan for this week that is still generating (its job queued or running) is
        returned as is, whatever `budget_cents` says, and uses no quota. Otherwise one unit of
        the day's quota is taken and the plan and its job are inserted; None when `limit` is
        reached. If anything fails or the call is cancelled, the transaction (quota included)
        is rolled back."""
        ...

    async def get(self, user_id: uuid.UUID, plan_id: uuid.UUID) -> PlanRow | None: ...

    async def list_plans(self, user_id: uuid.UUID, week_start: date | None) -> list[PlanRow]:
        """The caller's non-archived plans, newest first, without meals."""
        ...


class PlanJobRepo(Protocol):
    """What the plan job needs. Nothing here commits: the job owns the transaction."""

    async def load_for_job(self, plan_id: uuid.UUID, user_id: uuid.UUID) -> PlanJobRow | None: ...

    async def recipe_titles(self, user_id: uuid.UUID) -> list[str]: ...

    async def perishable(self, ingredient_ids: Collection[uuid.UUID]) -> frozenset[uuid.UUID]: ...

    async def save_ready(self, plan_id: uuid.UUID, user_id: uuid.UUID, plan: ReadyPlan) -> bool:
        """False (nothing written) when the plan is no longer `generating`."""
        ...

    async def save_infeasible(
        self, plan_id: uuid.UUID, user_id: uuid.UUID, plan: InfeasiblePlan
    ) -> bool: ...


_PLAN_COLUMNS = """
    p.id, p.week_start, p.status::text as status, p.budget_cents, p.total_est_cents, p.solver,
    p.relaxed_constraints, p.explanation, p.notes_source, p.variety_score, p.infeasible_reason,
    p.min_feasible_budget_cents, p.feasible_budget_cents, p.job_id, j.status as job_status,
    p.created_at, p.updated_at
"""


def _plan_row(row: Any, meals: tuple[PlanMealRow, ...] = ()) -> PlanRow:
    return PlanRow(
        id=row.id,
        week_start=row.week_start,
        status=row.status,
        budget_cents=row.budget_cents,
        total_est_cents=row.total_est_cents,
        solver=row.solver,
        relaxed_constraints=list(row.relaxed_constraints or ()),
        explanation=row.explanation,
        notes_source=row.notes_source,
        variety_score=row.variety_score,
        infeasible_reason=row.infeasible_reason,
        min_feasible_budget_cents=row.min_feasible_budget_cents,
        feasible_budget_cents=row.feasible_budget_cents,
        job_id=row.job_id,
        job_status=row.job_status,
        created_at=row.created_at,
        updated_at=row.updated_at,
        meals=meals,
    )


class SqlPlanRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # --- API ---

    async def _find_inflight(
        self, user_id: uuid.UUID, week_start: date
    ) -> tuple[uuid.UUID, uuid.UUID] | None:
        row = (
            await self._session.execute(
                text(
                    """
                    select p.id, p.job_id from meal_plans p join jobs j on j.id = p.job_id
                    where p.user_id = :u and p.week_start = :w and p.status = 'generating'
                      and j.status in ('queued', 'running')
                    order by p.created_at desc limit 1
                    """
                ),
                {"u": user_id, "w": week_start},
            )
        ).first()
        return None if row is None else (row.id, row.job_id)

    async def _consume(self, user_id: uuid.UUID, day: date, limit: int) -> bool:
        row = (
            await self._session.execute(
                text(
                    """
                    insert into usage_counters (user_id, day, plan_generations) values (:u, :d, 1)
                    on conflict (user_id, day) do update
                        set plan_generations = usage_counters.plan_generations + 1
                    where usage_counters.plan_generations < :limit
                    returning plan_generations
                    """
                ),
                {"u": user_id, "d": day, "limit": limit},
            )
        ).first()
        return row is not None

    async def _create(
        self, user_id: uuid.UUID, week_start: date, budget_cents: int
    ) -> tuple[uuid.UUID, uuid.UUID]:
        plan_id: uuid.UUID = (
            await self._session.execute(
                text(
                    """
                    insert into meal_plans (user_id, week_start, budget_cents, status)
                    values (:u, :w, :b, 'generating') returning id
                    """
                ),
                {"u": user_id, "w": week_start, "b": budget_cents},
            )
        ).scalar_one()
        job_id: uuid.UUID = (
            await self._session.execute(
                text(
                    """
                    insert into jobs (kind, ref_id, payload, user_id)
                    values (cast(:kind as job_kind), :plan, cast(:payload as jsonb), :u)
                    returning id
                    """
                ),
                {
                    "kind": KIND,
                    "plan": plan_id,
                    "payload": json.dumps({"plan_id": str(plan_id)}),
                    "u": user_id,
                },
            )  # fmt: skip
        ).scalar_one()
        await self._session.execute(
            text("update meal_plans set job_id = :j where id = :p and user_id = :u"),
            {"j": job_id, "p": plan_id, "u": user_id},
        )
        return plan_id, job_id

    async def start_generating(
        self, user_id: uuid.UUID, week_start: date, budget_cents: int, day: date, limit: int
    ) -> PlanStart | None:
        try:
            # Serialize this user's starts: two requests must not both pass the in-flight check.
            await self._session.execute(
                text("select 1 from profiles where id = :u for update"), {"u": user_id}
            )
            if (inflight := await self._find_inflight(user_id, week_start)) is not None:
                await self._session.commit()
                return PlanStart(inflight[0], inflight[1], created=False)
            if not await self._consume(user_id, day, limit):
                await self._session.commit()
                return None
            plan_id, job_id = await self._create(user_id, week_start, budget_cents)
            await self._session.commit()
        except BaseException:  # includes cancellation: the quota goes back with the rollback
            await self._session.rollback()
            raise
        return PlanStart(plan_id, job_id, created=True)

    async def get(self, user_id: uuid.UUID, plan_id: uuid.UUID) -> PlanRow | None:
        row = (
            await self._session.execute(
                text(
                    f"""
                    select {_PLAN_COLUMNS}
                    from meal_plans p left join jobs j on j.id = p.job_id
                    where p.id = :p and p.user_id = :u
                    """
                ),
                {"p": plan_id, "u": user_id},
            )
        ).first()
        if row is None:
            return None
        meal_rows = (
            await self._session.execute(
                text(
                    """
                    select m.id, m.day, m.slot, m.recipe_id, r.title, r.cuisine,
                        r.source_type::text as source_type, r.image_path, r.cook_minutes,
                        m.servings, m.is_leftover_of, m.transformation_note, m.est_cost_cents,
                        m.locked
                    from plan_meals m join recipes r on r.id = m.recipe_id
                    where m.plan_id = :p
                    order by m.day, m.slot
                    """
                ),
                {"p": plan_id},
            )
        ).all()
        day_of = {m.id: m.day for m in meal_rows}
        meals = tuple(
            PlanMealRow(
                id=m.id,
                day=m.day,
                slot=m.slot,
                recipe_id=m.recipe_id,
                title=m.title,
                cuisine=m.cuisine,
                source_type=m.source_type,
                image_path=m.image_path,
                cook_minutes=m.cook_minutes,
                servings=m.servings,
                is_leftover_of=m.is_leftover_of,
                leftover_from_day=day_of.get(m.is_leftover_of) if m.is_leftover_of else None,
                transformation_note=m.transformation_note,
                est_cost_cents=m.est_cost_cents,
                locked=m.locked,
            )
            for m in meal_rows
        )
        return _plan_row(row, meals)

    async def list_plans(self, user_id: uuid.UUID, week_start: date | None) -> list[PlanRow]:
        rows = (
            await self._session.execute(
                text(
                    f"""
                    select {_PLAN_COLUMNS}
                    from meal_plans p left join jobs j on j.id = p.job_id
                    where p.user_id = :u and p.status <> 'archived'
                      and (cast(:w as date) is null or p.week_start = :w)
                    order by p.created_at desc, p.id
                    """
                ),
                {"u": user_id, "w": week_start},
            )
        ).all()
        return [_plan_row(r) for r in rows]

    # --- Worker ---

    async def load_for_job(self, plan_id: uuid.UUID, user_id: uuid.UUID) -> PlanJobRow | None:
        row = (
            await self._session.execute(
                text(
                    "select status::text as status, week_start, budget_cents from meal_plans "
                    "where id = :p and user_id = :u"
                ),
                {"p": plan_id, "u": user_id},
            )
        ).first()
        return None if row is None else PlanJobRow(row.status, row.week_start, row.budget_cents)

    async def recipe_titles(self, user_id: uuid.UUID) -> list[str]:
        rows = await self._session.execute(
            text("select title from recipes where user_id = :u order by created_at, id"),
            {"u": user_id},
        )
        return [r.title for r in rows]

    async def perishable(self, ingredient_ids: Collection[uuid.UUID]) -> frozenset[uuid.UUID]:
        if not ingredient_ids:
            return frozenset()
        rows = await self._session.execute(
            text("select id from ingredients where id = any(:ids) and shelf_life_days <= :days"),
            {"ids": list(ingredient_ids), "days": PERISHABLE_DAYS},
        )
        return frozenset(r.id for r in rows)

    async def _lock_generating(self, plan_id: uuid.UUID, user_id: uuid.UUID) -> date | None:
        """Serialize this user's plan writes, then return the week of a plan still generating."""
        await self._session.execute(
            text("select 1 from profiles where id = :u for update"), {"u": user_id}
        )
        row = (
            await self._session.execute(
                text(
                    "select week_start from meal_plans "
                    "where id = :p and user_id = :u and status = 'generating' for update"
                ),
                {"p": plan_id, "u": user_id},
            )
        ).first()
        return None if row is None else row.week_start

    async def save_ready(self, plan_id: uuid.UUID, user_id: uuid.UUID, plan: ReadyPlan) -> bool:
        week_start = await self._lock_generating(plan_id, user_id)
        if week_start is None:
            return False
        await self._session.execute(
            text("delete from plan_meals where plan_id = :p"), {"p": plan_id}
        )
        # The unique index allows one ready/active plan per user and week.
        await self._session.execute(
            text(
                """
                update meal_plans set status = 'archived', updated_at = now()
                where user_id = :u and week_start = :w and id <> :p
                  and status in ('ready', 'active')
                """
            ),
            {"u": user_id, "w": week_start, "p": plan_id},
        )
        meal_ids: dict[int, uuid.UUID] = {}
        for meal in sorted(plan.meals, key=lambda m: m.day):
            source = (
                None if meal.leftover_from_day is None else meal_ids.get(meal.leftover_from_day)
            )
            meal_ids[meal.day] = (
                await self._session.execute(
                    text(
                        """
                        insert into plan_meals (plan_id, day, slot, recipe_id, servings,
                            is_leftover_of, transformation_note, est_cost_cents)
                        values (:p, :day, 'dinner', :r, :s, :src, :note, :cost) returning id
                        """
                    ),
                    {
                        "p": plan_id,
                        "day": meal.day,
                        "r": meal.recipe_id,
                        "s": meal.servings,
                        "src": source,
                        "note": meal.transformation_note,
                        "cost": meal.est_cost_cents,
                    },
                )
            ).scalar_one()
        await self._session.execute(
            text(
                """
                update meal_plans set status = 'ready', total_est_cents = :total, solver = :solver,
                    relaxed_constraints = :relaxed, explanation = :explanation,
                    notes_source = :notes_source, variety_score = :variety, updated_at = now()
                where id = :p and user_id = :u
                """
            ),
            {
                "p": plan_id,
                "u": user_id,
                "total": plan.total_est_cents,
                "solver": plan.solver,
                "relaxed": list(plan.relaxed_constraints),
                "explanation": plan.explanation,
                "notes_source": plan.notes_source,
                "variety": plan.variety_score,
            },
        )
        return True

    async def save_infeasible(
        self, plan_id: uuid.UUID, user_id: uuid.UUID, plan: InfeasiblePlan
    ) -> bool:
        if await self._lock_generating(plan_id, user_id) is None:
            return False
        await self._session.execute(
            text(
                """
                update meal_plans set status = 'infeasible', infeasible_reason = :reason,
                    min_feasible_budget_cents = :minimum, feasible_budget_cents = :feasible,
                    relaxed_constraints = :relaxed, solver = :solver, explanation = :explanation,
                    updated_at = now()
                where id = :p and user_id = :u
                """
            ),
            {
                "p": plan_id,
                "u": user_id,
                "reason": plan.reason,
                "minimum": plan.min_feasible_budget_cents,
                "feasible": plan.feasible_budget_cents,
                "relaxed": list(plan.relaxed_constraints),
                "solver": plan.solver,
                "explanation": plan.explanation,
            },
        )
        return True


def get_plan_repo(session: Annotated[AsyncSession, Depends(get_session)]) -> PlanRepo:
    return SqlPlanRepo(session)
