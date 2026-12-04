"""The plan job (SSD 6): pool, AI fill, prices, solve, notes, save.

The job has a fixed time budget (`JOB_BUDGET_SECONDS`, inside the worker's 420 s limit). Every
slow step gets what is left after the steps that must still run, so a plan is always saved:

    deadline - SOLVE_RESERVE (solve and the cheaper-recipes retry diagnosis)
             - PERSIST_RESERVE (the final write)
             - NOTES_MIN (the notes call, which may be skipped for the template)

A failed or slow model call never fails the plan: AI fill and notes fall back (a thinner pool,
template notes), and unpriced ingredients drop their recipes out of the solve. The job fails only
on a missing plan or profile (permanent) or a database error (transient for connection trouble).

A regeneration (payload `mode: "regenerate"`, JYR-33) runs the same steps on a plan that is
already `ready` or `active`, with its locked dinners fixed, and replaces the week in place only
if it finds one and nothing it read has changed. Otherwise the plan is left exactly as it was and
the job's result says why (`outcome`). It counts as the plan generation it was queued as.

Nothing here logs titles, ingredient names, notes, the explanation, allergies, diet, dislikes,
the budget, the ZIP or payloads: counts, statuses and durations only.
"""

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from sqlalchemy.exc import InterfaceError, OperationalError

from mise.db.pantry import PantryRepo
from mise.db.plans import (
    EDITABLE_STATUSES,
    REGENERATE_MODE,
    EditPlan,
    InfeasiblePlan,
    PlanEditError,
    PlanJobRepo,
    PlanMealWrite,
    ReadyPlan,
    WeekGuard,
)
from mise.db.prices import PriceRepo
from mise.db.profiles import ProfileRepo
from mise.db.recipes import RecipeRepo
from mise.jobs.errors import PermanentJobError, TransientJobError
from mise.jobs.queue import Job, JobResult
from mise.llm.client import LLMClient
from mise.llm.errors import LLMError
from mise.llm.schemas import (
    AI_FILL_TIMEOUT_SECONDS,
    PLAN_NOTES_MAX_TOKENS,
    PLAN_NOTES_SCHEMA,
    PLAN_NOTES_TIMEOUT_SECONDS,
)
from mise.log import get_logger
from mise.planner.ai_fill import AiFillContext, build_context, needs_ai_fill
from mise.planner.ai_fill_service import AiFillResult, ai_fill
from mise.planner.costs import meal_costs
from mise.planner.diet import CatalogIngredient
from mise.planner.ingredients import supplies_for
from mise.planner.notes import (
    CALL_NAME,
    SYSTEM_PROMPT,
    InfeasibleReason,
    NotesInput,
    PlanNotes,
    build_user_message,
    finalize_notes,
    infeasible_explanation,
    notes_input_for,
)
from mise.planner.plan_edit import pinned_recipes, regeneration_locks
from mise.planner.pool import PoolProfile, PoolRecipe, PoolResult, build_pool
from mise.planner.solver import DAYS, LockedMeal, WeekSolution, solve_week, variety_score
from mise.pricing.provider import IngredientInfo, PriceQuote
from mise.recipes.canonicalize import IngredientMatcher
from mise.schemas.pantry import PantryItemOut
from mise.schemas.profile import ProfileOut
from mise.schemas.recipes import RecipeOut

log = get_logger("mise.planner")

JOB_BUDGET_SECONDS = 400.0  # the worker kills a job at 420 s
SOLVE_RESERVE_SECONDS = 40.0
PERSIST_RESERVE_SECONDS = 10.0
NOTES_MIN_SECONDS = 10.0
AI_FILL_SLACK_SECONDS = 20.0
AI_FILL_MIN_SECONDS = 30.0
CHEAP_RETRY_MIN_SECONDS = 120.0  # time left before the first solve that allows the retry
MAX_PANTRY_ITEMS = 500


class PoolSource(Protocol):
    async def load(
        self, user_id: uuid.UUID
    ) -> tuple[list[PoolRecipe], dict[uuid.UUID, CatalogIngredient]]: ...

    async def catalog(self, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, CatalogIngredient]: ...


class Quoter(Protocol):
    async def quote(
        self, user_id: uuid.UUID, ingredient_ids: Sequence[uuid.UUID], zip3: str
    ) -> list[PriceQuote]: ...


Step = Callable[[], Awaitable[None]]


@dataclass
class FillScope:
    """What AI fill uses, on a session of its own. If the fill is cut off mid-query only that
    session is thrown away; the job's session, and the plan, are not affected."""

    matcher: IngredientMatcher
    catalog: PoolSource
    repo: RecipeRepo
    commit: Step


@dataclass
class PlanDeps:
    plans: PlanJobRepo
    profiles: ProfileRepo
    pool: PoolSource
    recipes: RecipeRepo
    pantry: PantryRepo
    prices: PriceRepo
    # Builds the price service; its argument is how many seconds pricing may still take.
    quoter_for: Callable[[Callable[[], float]], Quoter]
    llm: LLMClient
    fill_scope: Callable[[], AbstractAsyncContextManager[FillScope]]
    commit: Step
    solve: Callable[..., WeekSolution] = solve_week
    clock: Callable[[], float] = time.monotonic


@dataclass
class _AiFillStats:
    runs: int = 0
    saved: int = 0
    failure: str | None = None


@dataclass
class _Run:
    job: Job
    deps: PlanDeps
    plan_id: uuid.UUID
    deadline: float = 0.0
    uid: uuid.UUID = field(default_factory=uuid.uuid4)
    profile: ProfileOut | None = None
    pool_profile: PoolProfile | None = None
    zip3: str = "000"
    budget: int = 0
    pool: PoolResult = field(default_factory=PoolResult)
    details: dict[uuid.UUID, RecipeOut] = field(default_factory=dict)
    titles: list[str] = field(default_factory=list)
    pantry: dict[uuid.UUID, PantryItemOut] = field(default_factory=dict)
    catalog_info: dict[uuid.UUID, IngredientInfo] = field(default_factory=dict)
    quotes: dict[uuid.UUID, PriceQuote] = field(default_factory=dict)
    perishable: frozenset[uuid.UUID] = frozenset()
    asked_prices: set[uuid.UUID] = field(default_factory=set)
    fill: _AiFillStats = field(default_factory=_AiFillStats)
    locked: dict[int, LockedMeal] = field(default_factory=dict)  # regeneration only

    def remaining(self) -> float:
        return self.deadline - self.deps.clock()

    def price_slack(self) -> float:
        return (
            self.remaining() - SOLVE_RESERVE_SECONDS - PERSIST_RESERVE_SECONDS - NOTES_MIN_SECONDS
        )

    async def run(self) -> JobResult:
        d = self.deps
        self.deadline = d.clock() + JOB_BUDGET_SECONDS
        assert self.job.user_id is not None
        self.uid = self.job.user_id
        log.info("plan_job_started", job=str(self.job.id)[:8])

        if self.job.payload.get("mode") == REGENERATE_MODE:
            return await self._regenerate()
        plan = await d.plans.load_for_job(self.plan_id, self.uid)
        if plan is None:
            raise PermanentJobError("plan not found")
        if plan.status != "generating":
            return {"plan_id": str(self.plan_id), "status": plan.status}
        if plan.budget_cents is None:
            raise PermanentJobError("plan has no budget")
        await self._start(plan.budget_cents)

        solution = await self._fill_price_solve()
        if solution.meals:
            return await self._save_ready(solution)
        return await self._save_infeasible(solution)

    async def _start(self, budget_cents: int) -> None:
        profile = await self.deps.profiles.get(self.uid)
        if profile is None:
            raise PermanentJobError("profile not found")
        self.profile = profile
        self.budget = budget_cents
        self.zip3 = (profile.zip or "")[:3] or "000"
        self.pool_profile = PoolProfile(
            user_id=self.uid,
            allergies=frozenset(profile.allergies),
            diet=frozenset(profile.diet),
            dislikes=frozenset(profile.dislikes),
            max_cook_minutes=profile.max_cook_minutes,
        )

    async def _fill_price_solve(self, *, loaded: bool = False) -> WeekSolution:
        """Pool, AI fill when the pool is thin, prices, then the solve (with its cheaper-recipes
        retry). Locked dinners (a regeneration) are carried through both solves."""
        if not loaded:
            await self._load_pool()
        if needs_ai_fill(self.pool, self.details):
            await self._fill(cheap=False, budget=self._fill_budget(extra=AI_FILL_SLACK_SECONDS))
        await self._price()

        allow_retry = self.remaining() >= CHEAP_RETRY_MIN_SECONDS + SOLVE_RESERVE_SECONDS
        solution = await self._solve(allow_retry=allow_retry)
        if solution.retry_with_ai_fill:
            await self._fill(cheap=True, budget=self._fill_budget())
            await self._price()
            # Always solve again: with the retry off, a failed week gets its budget diagnosis.
            solution = await self._solve(allow_retry=False)
        return solution

    async def _regenerate(self) -> JobResult:
        d = self.deps
        edit = await d.plans.load_for_edit(self.uid, self.plan_id)
        if edit is None:
            raise PermanentJobError("plan not found")
        if edit.status not in EDITABLE_STATUSES:
            return self._outcome("skipped")
        if edit.budget_cents is None:
            raise PermanentJobError("plan has no budget")
        if not self._is_base(edit):
            log.info("regeneration_done", outcome="stale", reason="plan_changed")
            return self._outcome("stale")
        await self._start(edit.budget_cents)
        pinned = pinned_recipes(edit.meals)
        self.locked = regeneration_locks(edit.meals)

        # Cheap checks first: no model call is made for a regeneration that cannot keep its locks.
        await self._load_pool()
        if self._blocked(pinned):
            return self._outcome("locked_ineligible")
        solution = await self._fill_price_solve(loaded=True)
        if not solution.meals:
            unpriced = bool(set(pinned.values()) & set(solution.unpriced_recipes))
            outcome = "locked_ineligible" if self._blocked(pinned) or unpriced else "infeasible"
            log.info("regeneration_done", outcome=outcome)
            return self._outcome(outcome, solution)
        if any(pinned.get(m.day, m.recipe_id) != m.recipe_id for m in solution.meals):
            # Never keep a week that moved a locked dinner.
            log.error("regeneration_lock_moved")
            return self._outcome("locked_ineligible", solution)
        return await self._save_regenerated(solution, edit)

    def _is_base(self, edit: EditPlan) -> bool:
        """The plan is still the version this regeneration was queued for."""
        base = self.job.payload.get("base")
        if base is None:
            return True
        try:
            return datetime.fromisoformat(str(base)) == edit.updated_at
        except ValueError:
            return False

    def _blocked(self, pinned: Mapping[int, uuid.UUID]) -> bool:
        """A pinned recipe is no longer in the pool (profile, deleted recipe, unmatched)."""
        eligible = {e.id for e in self.pool.eligible}
        return any(rid not in eligible for rid in pinned.values())

    def _outcome(
        self, outcome: str, solution: WeekSolution | None = None, notes_source: str | None = None
    ) -> JobResult:
        return {
            "plan_id": str(self.plan_id),
            "status": "ready",
            "outcome": outcome,
            "solver": solution.solver.value if solution else None,
            "notes_source": notes_source,
            "ai_fill": {
                "runs": self.fill.runs,
                "saved": self.fill.saved,
                "failure": self.fill.failure,
            },
        }

    async def _save_regenerated(self, solution: WeekSolution, edit: EditPlan) -> JobResult:
        d = self.deps
        notes = await self._notes(self._notes_input(solution))
        plan = self._ready_plan(solution, notes)
        assert self.profile is not None
        guard = WeekGuard(
            plan=edit,
            profile_updated_at=self.profile.updated_at,
            recipes={m.recipe_id: self.details[m.recipe_id].updated_at for m in plan.meals},
        )
        try:
            await d.plans.save_regenerated(self.plan_id, self.uid, guard, plan)
        except PlanEditError as exc:
            await d.commit()  # nothing was written; this only releases the locks
            log.info("regeneration_done", outcome="stale", reason=exc.code)
            return self._outcome("stale", solution)
        await d.commit()
        log.info("regeneration_done", outcome="applied")
        return self._outcome("applied", solution, notes.source)

    # --- steps ---

    async def _load_pool(self) -> None:
        d = self.deps
        assert self.pool_profile is not None
        recipes, catalog = await d.pool.load(self.uid)
        built = build_pool(recipes, self.pool_profile, catalog)
        for entry in built.eligible:
            detail = await d.recipes.get(self.uid, entry.id)
            if detail is not None:  # a recipe deleted since the pool was read is skipped
                self.details[entry.id] = detail
        self.pool = PoolResult([e for e in built.eligible if e.id in self.details], built.excluded)
        self.titles = await d.plans.recipe_titles(self.uid)
        items = await d.pantry.list_page(self.uid, MAX_PANTRY_ITEMS, None)
        self.pantry = {item.ingredient_id: item for item in items}
        log.info("pool_built", eligible=len(self.pool.eligible), excluded=len(built.excluded))

    def _fill_budget(self, extra: float = 0.0) -> float:
        left = self.remaining() - SOLVE_RESERVE_SECONDS - PERSIST_RESERVE_SECONDS
        return min(AI_FILL_TIMEOUT_SECONDS, left - NOTES_MIN_SECONDS - extra)

    async def _fill(self, *, cheap: bool, budget: float) -> None:
        d = self.deps
        assert self.profile is not None and self.pool_profile is not None
        if budget < AI_FILL_MIN_SECONDS:
            log.warning("ai_fill_skipped", reason="no_time", cheap=cheap)
            return
        ctx = build_context(
            self.profile,
            [self.details[e.id] for e in self.pool.eligible],
            self.titles,
            [item.name for item in self.pantry.values()],
            cheap=cheap,
        )
        await d.commit()  # end the read transaction: no connection is held during the model call
        try:
            result = await asyncio.wait_for(self._run_fill(ctx), budget)
        except TimeoutError:
            # The fill's own session is discarded without a commit: no AI recipe is saved.
            log.warning("ai_fill_failed", reason="timeout", cheap=cheap)
            self.fill.failure = "timeout"
            return
        self.fill.runs += 1
        self.fill.saved += len(result.saved)
        self.fill.failure = result.failure
        self.pool = PoolResult([*self.pool.eligible, *result.pool_entries], self.pool.excluded)
        for recipe in result.saved:
            self.details[recipe.id] = recipe
            self.titles.append(recipe.title)

    async def _run_fill(self, ctx: AiFillContext) -> AiFillResult:
        d = self.deps
        assert self.pool_profile is not None
        async with d.fill_scope() as scope:
            result = await ai_fill(
                user_id=self.uid,
                ctx=ctx,
                profile=self.pool_profile,
                existing_titles=self.titles,
                llm=d.llm,
                matcher=scope.matcher,
                catalog=scope.catalog,
                repo=scope.repo,
            )
            await scope.commit()
        return result

    async def _price(self) -> None:
        d = self.deps
        ids = sorted(
            {
                line.ingredient_id
                for recipe in self.details.values()
                for line in recipe.ingredients
                if line.ingredient_id is not None
            }
            - self.asked_prices
        )
        if ids:
            self.catalog_info.update(await d.prices.get_ingredients(ids))
            quotes = await d.quoter_for(self.price_slack).quote(self.uid, ids, self.zip3)
            self.quotes.update({q.ingredient_id: q for q in quotes})
            self.perishable |= await d.plans.perishable(ids)
            self.asked_prices.update(ids)
        await d.commit()  # price estimates the provider saved

    async def _solve(self, *, allow_retry: bool) -> WeekSolution:
        d = self.deps
        assert self.profile is not None
        started = d.clock()
        # CP-SAT is CPU-bound and sync: keep it off the event loop.
        extra: dict[str, Any] = {"locked": self.locked} if self.locked else {}
        solution: WeekSolution = await asyncio.to_thread(
            d.solve,
            self.pool,
            self.details,
            **extra,
            household_size=self.profile.household_size,
            budget_cents=self.budget,
            catalog=self.catalog_info,
            quotes=self.quotes,
            pantry=self.pantry,
            perishable=self.perishable,
            liked_cuisines=frozenset(self.profile.cuisine_prefs.liked),
            total_time_limit_seconds=max(
                1.0,
                min(
                    SOLVE_RESERVE_SECONDS,
                    self.remaining() - PERSIST_RESERVE_SECONDS - NOTES_MIN_SECONDS,
                ),
            ),
            recover=True,
            allow_ai_fill_retry=allow_retry,
        )
        log.info(
            "solve_done",
            status=solution.status.value,
            solver=solution.solver.value,
            relaxed=len(solution.relaxed_constraints),
            retry=solution.retry_with_ai_fill,
            duration_ms=round((d.clock() - started) * 1000),
        )
        return solution

    def _notes_input(self, solution: WeekSolution) -> NotesInput:
        assert self.profile is not None
        return notes_input_for(
            solution,
            self.details,
            self.catalog_info,
            household_size=self.profile.household_size,
            budget_cents=self.budget,
        )

    async def _notes(self, inp: NotesInput) -> PlanNotes:
        await self.deps.commit()  # no transaction open during the model call
        available = self.remaining() - PERSIST_RESERVE_SECONDS
        data: Mapping[str, Any] | None = None
        if available >= NOTES_MIN_SECONDS:
            timeout = min(PLAN_NOTES_TIMEOUT_SECONDS, available)
            try:
                # The LLM client's own timeout starts only after its semaphore is acquired.
                result = await asyncio.wait_for(
                    self.deps.llm.call(
                        name=CALL_NAME,
                        user_id=self.uid,
                        system=SYSTEM_PROMPT,
                        user=build_user_message(inp),
                        schema=PLAN_NOTES_SCHEMA,
                        max_tokens=PLAN_NOTES_MAX_TOKENS,
                        timeout=timeout,
                    ),
                    timeout,
                )
                data = result.data
            except (LLMError, TimeoutError) as exc:
                log.warning("notes_failed", error_type=type(exc).__name__)
        notes = finalize_notes(inp, data)
        log.info("notes_done", source=notes.source)
        return notes

    async def _save_ready(self, solution: WeekSolution) -> JobResult:
        d = self.deps
        inp = self._notes_input(solution)
        notes = await self._notes(inp)
        plan = self._ready_plan(solution, notes)
        saved = await d.plans.save_ready(self.plan_id, self.uid, plan)
        await d.commit()
        log.info("plan_saved", status="ready" if saved else "skipped", infeasible_reason=None)
        return self._result("ready" if saved else "skipped", solution, notes.source)

    def _ready_plan(self, solution: WeekSolution, notes: PlanNotes) -> ReadyPlan:
        assert solution.total_cost_cents is not None
        supplies = supplies_for(self.catalog_info, self.quotes, self.pantry)
        costs = meal_costs(solution, self.details, supplies)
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
            variety_score=variety_score([self.details[m.recipe_id] for m in solution.meals]),
        )

    def _infeasible_reason(self, solution: WeekSolution) -> tuple[InfeasibleReason, int]:
        usable = len({e.id for e in self.pool.eligible} - set(solution.unpriced_recipes))
        if usable < DAYS:
            return "too_few_recipes", usable
        if (
            solution.min_feasible_budget_cents is not None
            or solution.feasible_budget_cents is not None
        ):
            return "over_budget", usable
        return "no_solution", usable

    async def _save_infeasible(self, solution: WeekSolution) -> JobResult:
        d = self.deps
        reason, usable = self._infeasible_reason(solution)
        plan = InfeasiblePlan(
            reason=reason,
            min_feasible_budget_cents=solution.min_feasible_budget_cents,
            feasible_budget_cents=solution.feasible_budget_cents,
            relaxed_constraints=[c.value for c in solution.relaxed_constraints],
            solver=solution.solver.value,
            explanation=infeasible_explanation(
                reason,
                usable_recipes=usable,
                min_feasible_budget_cents=solution.min_feasible_budget_cents,
                feasible_budget_cents=solution.feasible_budget_cents,
            ),
        )
        saved = await d.plans.save_infeasible(self.plan_id, self.uid, plan)
        await d.commit()
        log.info(
            "plan_saved", status="infeasible" if saved else "skipped", infeasible_reason=reason
        )
        return self._result("infeasible" if saved else "skipped", solution, None)

    def _result(self, status: str, solution: WeekSolution, notes_source: str | None) -> JobResult:
        return {
            "plan_id": str(self.plan_id),
            "status": status,
            "solver": solution.solver.value,
            "notes_source": notes_source,
            "ai_fill": {
                "runs": self.fill.runs,
                "saved": self.fill.saved,
                "failure": self.fill.failure,
            },
        }


async def run_plan(job: Job, deps: PlanDeps) -> JobResult:
    """Build one plan. Raises PermanentJobError for a missing plan or profile and
    TransientJobError for database connection trouble; everything else is handled inside."""
    if job.user_id is None:
        raise PermanentJobError("job has no user")
    try:
        plan_id = uuid.UUID(str(job.payload["plan_id"]))
    except (KeyError, ValueError):
        raise PermanentJobError("invalid job payload") from None
    try:
        return await _Run(job, deps, plan_id).run()
    except (OperationalError, InterfaceError, OSError) as exc:
        raise TransientJobError(type(exc).__name__) from exc
