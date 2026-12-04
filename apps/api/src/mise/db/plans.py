"""Plan persistence. The API and worker use the service role (RLS does not apply), so every
query filters on the owner's user_id.

A plan is created `generating` together with its `generate_plan` job in one transaction. The
worker later fills it in one transaction (`save_ready` / `save_infeasible`). Callers commit,
except where noted (the quota methods commit like the import quota does).

Plan edits (JYR-33) change a `ready` or `active` plan in place. Every edit transaction locks the
user's profile row and then the plan row, so edits, regeneration starts and the regeneration
write run one at a time. `meal_plans.updated_at` is the plan's version: every edit sets it to
`clock_timestamp()`, and a write that was computed from an older read fails with
`PlanEditError("stale")` instead of overwriting newer work.
"""

import json
import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Annotated, Any, Protocol

from fastapi import Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from mise.db.session import get_session

KIND = "generate_plan"
PERISHABLE_DAYS = 7
EDITABLE_STATUSES = ("ready", "active")
REGENERATE_MODE = "regenerate"


class PlanEditError(Exception):
    """A plan edit that was refused. `code` is the API error code (see routers/plans.py);
    `message` overrides that code's default text."""

    def __init__(self, code: str, message: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.message = message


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
    job_mode: str | None = None  # "regenerate" when job_id is a regeneration job
    job_outcome: str | None = None  # what a finished regeneration did (its result's `outcome`)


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


@dataclass(frozen=True)
class EditMeal:
    """A plan_meals row as an edit sees it."""

    id: uuid.UUID
    day: int
    recipe_id: uuid.UUID
    servings: int | None
    locked: bool
    is_leftover_of: uuid.UUID | None
    leftover_from_day: int | None

    @property
    def identity(self) -> tuple[uuid.UUID, int, uuid.UUID, bool, uuid.UUID | None]:
        """What a write must find unchanged: the row, its recipe, its lock and its link."""
        return (self.id, self.day, self.recipe_id, self.locked, self.is_leftover_of)


@dataclass(frozen=True)
class EditPlan:
    """A plan snapshot for an edit. `updated_at` is the version a write is checked against."""

    id: uuid.UUID
    status: str
    week_start: date
    budget_cents: int | None
    total_est_cents: int | None
    relaxed_constraints: tuple[str, ...]
    updated_at: datetime
    regenerating: bool  # a regeneration job is queued or running
    meals: tuple[EditMeal, ...]


@dataclass(frozen=True)
class WeekGuard:
    """What an edit read before it solved. The write is refused (`stale`) unless every part is
    still true under the write's own locks: the plan's version, each meal row with its recipe,
    lock and link, the profile's version, and each written recipe's version (so a recipe
    edited or deleted meanwhile cannot slip into the plan)."""

    plan: EditPlan
    profile_updated_at: datetime | None
    recipes: Mapping[uuid.UUID, datetime]  # recipe id -> updated_at, for every recipe written


@dataclass(frozen=True)
class RegenStart:
    job_id: uuid.UUID
    created: bool  # False when a regeneration already in flight was returned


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

    # --- Edits. These commit (or roll back) like the quota methods do. ---

    async def load_for_edit(self, user_id: uuid.UUID, plan_id: uuid.UUID) -> EditPlan | None: ...

    async def perishable(self, ingredient_ids: Collection[uuid.UUID]) -> frozenset[uuid.UUID]: ...

    async def end_read(self) -> None:
        """End the read transaction, so no connection sits idle in it during a long solve. The
        edit's write starts a transaction of its own and re-checks everything it read."""
        ...

    async def set_locked(
        self,
        user_id: uuid.UUID,
        plan_id: uuid.UUID,
        meal_id: uuid.UUID,
        locked: bool,
        expected_updated_at: datetime | None,
    ) -> None:
        """Lock or unlock one dinner. Raises PlanEditError: `not_found` (plan or meal),
        `not_editable`, `regenerating` or `stale` (the plan's version is not
        `expected_updated_at`). Setting the state a dinner already has changes nothing."""
        ...

    async def replace_week(
        self, user_id: uuid.UUID, plan_id: uuid.UUID, guard: WeekGuard, plan: ReadyPlan
    ) -> None:
        """Write a re-solved week in place: the meal rows keep their ids and locks. Raises
        PlanEditError `not_found`, `not_editable`, `regenerating` or `stale` (see WeekGuard)."""
        ...

    async def start_regenerating(
        self, user_id: uuid.UUID, plan_id: uuid.UUID, day: date, limit: int
    ) -> RegenStart | None:
        """Queue a whole-week regeneration. A regeneration already queued or running is returned
        as is and uses no quota. Otherwise one unit of the day's plan quota is taken (None when
        `limit` is reached). Raises PlanEditError `not_found` or `not_editable`."""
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

    async def load_for_edit(self, user_id: uuid.UUID, plan_id: uuid.UUID) -> EditPlan | None: ...

    async def save_regenerated(
        self, plan_id: uuid.UUID, user_id: uuid.UUID, guard: WeekGuard, plan: ReadyPlan
    ) -> None:
        """Replace the week of a plan with a regeneration's result, in the caller's
        transaction. Raises PlanEditError `stale` (nothing written) when anything the job read
        has changed; the plan then stays exactly as it was."""
        ...


_PLAN_COLUMNS = """
    p.id, p.week_start, p.status::text as status, p.budget_cents, p.total_est_cents, p.solver,
    p.relaxed_constraints, p.explanation, p.notes_source, p.variety_score, p.infeasible_reason,
    p.min_feasible_budget_cents, p.feasible_budget_cents, p.job_id, j.status as job_status,
    p.created_at, p.updated_at, j.payload ->> 'mode' as job_mode,
    j.result ->> 'outcome' as job_outcome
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
        job_mode=row.job_mode,
        job_outcome=row.job_outcome,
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

    # --- Edits ---

    async def end_read(self) -> None:
        await self._session.rollback()

    async def _lock_editable(self, user_id: uuid.UUID, plan_id: uuid.UUID) -> Any:
        """Lock the profile row and then the plan row; the plan row, or PlanEditError."""
        await self._session.execute(
            text("select 1 from profiles where id = :u for update"), {"u": user_id}
        )
        row = (
            await self._session.execute(
                text(
                    "select status::text as status, updated_at from meal_plans "
                    "where id = :p and user_id = :u for update"
                ),
                {"p": plan_id, "u": user_id},
            )
        ).first()
        if row is None:
            raise PlanEditError("not_found")
        if row.status not in EDITABLE_STATUSES:
            raise PlanEditError("not_editable")
        return row

    async def _inflight_regeneration(self, plan_id: uuid.UUID) -> uuid.UUID | None:
        # Only regeneration jobs count: the plan's own generation job may still read `running`
        # for a moment after it made the plan ready (the worker marks it done afterwards).
        return (
            await self._session.execute(
                text(
                    """
                    select id from jobs
                    where kind = cast(:kind as job_kind) and ref_id = :p
                      and payload ->> 'mode' = :mode and status in ('queued', 'running')
                    order by run_after, id limit 1
                    """
                ),
                {"kind": KIND, "p": plan_id, "mode": REGENERATE_MODE},
            )
        ).scalar_one_or_none()

    async def _edit_meals(self, plan_id: uuid.UUID) -> tuple[EditMeal, ...]:
        rows = (
            await self._session.execute(
                text(
                    "select id, day, recipe_id, servings, locked, is_leftover_of "
                    "from plan_meals where plan_id = :p order by day, slot"
                ),
                {"p": plan_id},
            )
        ).all()
        day_of = {r.id: r.day for r in rows}
        return tuple(
            EditMeal(
                id=r.id,
                day=r.day,
                recipe_id=r.recipe_id,
                servings=r.servings,
                locked=r.locked,
                is_leftover_of=r.is_leftover_of,
                leftover_from_day=day_of.get(r.is_leftover_of) if r.is_leftover_of else None,
            )
            for r in rows
        )

    async def load_for_edit(self, user_id: uuid.UUID, plan_id: uuid.UUID) -> EditPlan | None:
        row = (
            await self._session.execute(
                text(
                    """
                    select p.id, p.status::text as status, p.week_start, p.budget_cents,
                        p.total_est_cents, p.relaxed_constraints, p.updated_at,
                        exists (
                            select 1 from jobs j
                            where j.kind = cast(:kind as job_kind) and j.ref_id = p.id
                              and j.payload ->> 'mode' = :mode
                              and j.status in ('queued', 'running')
                        ) as regenerating
                    from meal_plans p where p.id = :p and p.user_id = :u
                    """
                ),
                {"kind": KIND, "mode": REGENERATE_MODE, "p": plan_id, "u": user_id},
            )
        ).first()
        if row is None:
            return None
        return EditPlan(
            id=row.id,
            status=row.status,
            week_start=row.week_start,
            budget_cents=row.budget_cents,
            total_est_cents=row.total_est_cents,
            relaxed_constraints=tuple(row.relaxed_constraints or ()),
            updated_at=row.updated_at,
            regenerating=row.regenerating,
            meals=await self._edit_meals(plan_id),
        )

    async def set_locked(
        self,
        user_id: uuid.UUID,
        plan_id: uuid.UUID,
        meal_id: uuid.UUID,
        locked: bool,
        expected_updated_at: datetime | None,
    ) -> None:
        try:
            plan = await self._lock_editable(user_id, plan_id)
            if await self._inflight_regeneration(plan_id) is not None:
                raise PlanEditError("regenerating")
            if expected_updated_at is not None and plan.updated_at != expected_updated_at:
                raise PlanEditError("stale")
            meal = (
                await self._session.execute(
                    text("select locked from plan_meals where id = :m and plan_id = :p"),
                    {"m": meal_id, "p": plan_id},
                )
            ).first()
            if meal is None:
                raise PlanEditError("not_found")
            if meal.locked != locked:
                await self._session.execute(
                    text("update plan_meals set locked = :l where id = :m and plan_id = :p"),
                    {"l": locked, "m": meal_id, "p": plan_id},
                )
                await self._touch(plan_id, user_id)
            await self._session.commit()
        except BaseException:
            await self._session.rollback()
            raise

    async def _touch(self, plan_id: uuid.UUID, user_id: uuid.UUID) -> None:
        """A new plan version. Clearing job_id drops the last regeneration's notice."""
        await self._session.execute(
            text(
                "update meal_plans set updated_at = clock_timestamp(), job_id = null "
                "where id = :p and user_id = :u"
            ),
            {"p": plan_id, "u": user_id},
        )

    async def _check_guard(self, user_id: uuid.UUID, guard: WeekGuard, plan: Any) -> None:
        """Everything the edit read must still be true; PlanEditError("stale") if not."""
        if plan.updated_at != guard.plan.updated_at:
            raise PlanEditError("stale")
        current = await self._edit_meals(guard.plan.id)
        if [m.identity for m in current] != [m.identity for m in guard.plan.meals]:
            raise PlanEditError("stale")
        if guard.profile_updated_at is not None:
            profile = (
                await self._session.execute(
                    text("select updated_at from profiles where id = :u"), {"u": user_id}
                )
            ).first()
            if profile is None or profile.updated_at != guard.profile_updated_at:
                raise PlanEditError("stale")
        if guard.recipes:
            rows = await self._session.execute(
                text("select id, updated_at from recipes where user_id = :u and id = any(:ids)"),
                {"u": user_id, "ids": list(guard.recipes)},
            )
            if {r.id: r.updated_at for r in rows} != dict(guard.recipes):
                raise PlanEditError("stale")

    async def _write_week(
        self, user_id: uuid.UUID, guard: WeekGuard, plan: ReadyPlan, *, keep_job: bool
    ) -> None:
        plan_id = guard.plan.id
        meal_ids = {m.day: m.id for m in guard.plan.meals}
        if sorted(meal_ids) != list(range(7)) or {m.day for m in plan.meals} != set(meal_ids):
            raise ValueError("a week replaces all seven dinners")
        if not {m.recipe_id for m in plan.meals} <= guard.recipes.keys():
            raise ValueError("every recipe written must be in the guard")
        for meal in plan.meals:
            source = None if meal.leftover_from_day is None else meal_ids[meal.leftover_from_day]
            await self._session.execute(
                text(
                    """
                    update plan_meals set recipe_id = :r, servings = :s, is_leftover_of = :src,
                        transformation_note = :note, est_cost_cents = :cost
                    where id = :m and plan_id = :p
                    """
                ),
                {
                    "m": meal_ids[meal.day],
                    "p": plan_id,
                    "r": meal.recipe_id,
                    "s": meal.servings,
                    "src": source,
                    "note": meal.transformation_note,
                    "cost": meal.est_cost_cents,
                },
            )
        await self._session.execute(
            text(
                """
                update meal_plans set total_est_cents = :total, solver = :solver,
                    relaxed_constraints = :relaxed, explanation = :explanation,
                    notes_source = :notes_source, variety_score = :variety,
                    updated_at = clock_timestamp(),
                    job_id = case when :keep then job_id else null end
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
                "keep": keep_job,
            },
        )

    async def replace_week(
        self, user_id: uuid.UUID, plan_id: uuid.UUID, guard: WeekGuard, plan: ReadyPlan
    ) -> None:
        try:
            row = await self._lock_editable(user_id, plan_id)
            if await self._inflight_regeneration(plan_id) is not None:
                raise PlanEditError("regenerating")
            await self._check_guard(user_id, guard, row)
            await self._write_week(user_id, guard, plan, keep_job=False)
            await self._session.commit()
        except BaseException:
            await self._session.rollback()
            raise

    async def save_regenerated(
        self, plan_id: uuid.UUID, user_id: uuid.UUID, guard: WeekGuard, plan: ReadyPlan
    ) -> None:
        row = await self._lock_editable(user_id, plan_id)
        await self._check_guard(user_id, guard, row)
        await self._write_week(user_id, guard, plan, keep_job=True)

    async def start_regenerating(
        self, user_id: uuid.UUID, plan_id: uuid.UUID, day: date, limit: int
    ) -> RegenStart | None:
        try:
            plan = await self._lock_editable(user_id, plan_id)
            if (inflight := await self._inflight_regeneration(plan_id)) is not None:
                await self._session.commit()
                return RegenStart(inflight, created=False)
            if not await self._consume(user_id, day, limit):
                await self._session.commit()
                return None
            payload = {
                "plan_id": str(plan_id),
                "mode": REGENERATE_MODE,
                "base": plan.updated_at.isoformat(),
            }
            job_id: uuid.UUID = (
                await self._session.execute(
                    text(
                        """
                        insert into jobs (kind, ref_id, payload, user_id)
                        values (cast(:kind as job_kind), :plan, cast(:payload as jsonb), :u)
                        returning id
                        """
                    ),
                    {"kind": KIND, "plan": plan_id, "payload": json.dumps(payload), "u": user_id},
                )
            ).scalar_one()
            await self._session.execute(
                text("update meal_plans set job_id = :j where id = :p and user_id = :u"),
                {"j": job_id, "p": plan_id, "u": user_id},
            )
            await self._session.commit()
        except BaseException:  # includes cancellation: the quota goes back with the rollback
            await self._session.rollback()
            raise
        return RegenStart(job_id, created=True)


def get_plan_repo(session: Annotated[AsyncSession, Depends(get_session)]) -> PlanRepo:
    return SqlPlanRepo(session)
