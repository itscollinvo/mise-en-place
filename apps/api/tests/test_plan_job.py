"""The plan job with fakes for every dependency. The solver is real unless a test scripts it."""

import asyncio
import json
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import pytest
import structlog.testing
from sqlalchemy.exc import OperationalError

import mise.planner.plan_job as plan_job
from mise.db.plans import PlanMealWrite
from mise.jobs.errors import PermanentJobError, TransientJobError
from mise.jobs.queue import Job
from mise.llm.errors import (
    LLMBudgetExceeded,
    LLMError,
    LLMFixtureMissing,
    LLMSchemaError,
    LLMTimeout,
    LLMUnavailable,
)
from mise.llm.schemas import PLAN_NOTES_SCHEMA
from mise.planner.ai_fill_service import AiFillResult
from mise.planner.diet import CatalogIngredient
from mise.planner.plan_job import FillScope, PlanDeps, run_plan
from mise.planner.pool import PoolRecipe
from mise.planner.solver import PlannedMeal, SolverKind, SolveStatus, WeekSolution
from mise.pricing.packages import PurchaseLine
from mise.schemas.profile import CuisinePrefs, ProfileIn
from mise.schemas.recipes import RecipeOut
from pantry_fakes import FakePantryRepo
from plan_fakes import FakeNotesLLM, FakePlanRepo, FakeProfileRepo, FakeQuoter
from price_fakes import FakePriceRepo, ing
from recipe_fakes import FakeMatcher, FakeRecipeRepo
from test_planner_solver import FLOUR, line, quote, recipe

USER = uuid.UUID("11111111-1111-1111-1111-111111111111")
FLOUR_CATALOG = {FLOUR: CatalogIngredient(FLOUR, "flour", "pantry_dry", frozenset())}
GOOD_NOTES = {"notes": [], "explanation": "Varied and cheap."}


class FakePool:
    def __init__(self, repo: FakeRecipeRepo) -> None:
        self.repo = repo

    async def load(self, user_id: uuid.UUID) -> Any:
        rows = [r for owner, r in self.repo.rows.values() if owner == user_id]
        pool = [
            PoolRecipe(r.id, user_id, r.cook_minutes, tuple(i.ingredient_id for i in r.ingredients))
            for r in rows
        ]
        return pool, dict(FLOUR_CATALOG)

    async def catalog(self, ids: Any) -> Any:
        return {i: c for i, c in FLOUR_CATALOG.items() if i in set(ids)}


class ScriptedSolve:
    """Stands in for solve_week: returns the scripted solutions in order (the last repeats)."""

    def __init__(self, *solutions: WeekSolution) -> None:
        self.solutions = list(solutions)
        self.calls: list[tuple[Any, dict[str, Any]]] = []

    def __call__(self, pool: Any, recipes: Any, **kwargs: Any) -> WeekSolution:
        self.calls.append((pool, kwargs))
        return self.solutions.pop(0) if len(self.solutions) > 1 else self.solutions[0]


class AiFillSpy:
    def __init__(self, *results: AiFillResult, delay: float = 0) -> None:
        self.results = list(results) or [AiFillResult(failure="llm_unavailable")]
        self.delay = delay
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> AiFillResult:
        self.calls.append(kwargs)
        if self.delay:
            await asyncio.sleep(self.delay)
        return self.results.pop(0) if len(self.results) > 1 else self.results[0]


@dataclass
class Harness:
    deps: PlanDeps
    plans: FakePlanRepo
    recipes: FakeRecipeRepo
    llm: FakeNotesLLM
    quoter: FakeQuoter
    commits: list[str]
    fill_commits: list[str]
    fill_sessions: list[str]
    plan_id: uuid.UUID

    def job(self, **over: Any) -> Job:
        fields: dict[str, Any] = {
            "id": uuid.uuid4(),
            "kind": "generate_plan",
            "payload": {"plan_id": str(self.plan_id)},
            "user_id": USER,
            "attempts": 1,
        }
        return Job(**{**fields, **over})

    def run(self, **over: Any) -> Any:
        return asyncio.run(run_plan(self.job(**over), self.deps))


def make(
    *,
    recipes: list[RecipeOut] | None = None,
    budget: int = 20000,
    llm: FakeNotesLLM | None = None,
    profile: ProfileIn | None = None,
    solve: Any = None,
    priced: bool = True,
    plan_status: str = "generating",
) -> Harness:
    recipes = recipes if recipes is not None else good_library()
    repo = FakeRecipeRepo()
    for r in recipes:
        repo.rows[r.id] = (USER, r)
    plans = FakePlanRepo()
    plan = plans.add(USER, budget_cents=budget, status=plan_status)
    plans.titles = [r.title for r in recipes]
    llm = llm if llm is not None else FakeNotesLLM(GOOD_NOTES)
    quoter = FakeQuoter([quote(FLOUR, price=500)] if priced else [])
    commits: list[str] = []
    fill_commits: list[str] = []
    fill_sessions: list[str] = []

    async def commit() -> None:
        commits.append("commit")

    async def fill_commit() -> None:
        fill_commits.append("commit")

    @asynccontextmanager
    async def fill_scope() -> Any:
        fill_sessions.append("open")
        yield FillScope(FakeMatcher({}), FakePool(repo), repo, fill_commit)

    deps = PlanDeps(
        plans=plans,
        profiles=FakeProfileRepo(profile or ProfileIn(household_size=2, zip="10001")),
        pool=FakePool(repo),
        recipes=repo,
        pantry=FakePantryRepo({}),
        prices=FakePriceRepo([ing(2, "flour", package_size=Decimal(1000), package_unit="g")]),
        quoter_for=lambda slack: quoter,
        llm=llm,  # type: ignore[arg-type]
        fill_scope=fill_scope,
        commit=commit,
    )
    if solve is not None:
        deps.solve = solve
    return Harness(deps, plans, repo, llm, quoter, commits, fill_commits, fill_sessions, plan.id)


def good_library(n: int = 12, **changes: Any) -> list[RecipeOut]:
    """Recipes with 4 cuisines, 3 flavors and 3 texture groups that cost a package a week."""
    return [recipe(i, ingredients=[line(FLOUR, "250")], **changes) for i in range(n)]


def infeasible(**changes: Any) -> WeekSolution:
    return WeekSolution(SolveStatus.INFEASIBLE, **changes)


def crafted_week(library: list[RecipeOut]) -> WeekSolution:
    """Seven dinners, the second one reusing the first one's leftovers."""
    meals = [PlannedMeal(0, library[0].id, 4, None), PlannedMeal(1, library[1].id, 2, 0)]
    meals += [PlannedMeal(d, library[d].id, 2, None) for d in range(2, 7)]
    return WeekSolution(
        SolveStatus.OPTIMAL,
        meals=tuple(meals),
        purchases={FLOUR: PurchaseLine(2, 1000, Decimal(1750), Decimal(250))},
        total_cost_cents=1300,
        solver=SolverKind.CPSAT,
    )


@pytest.fixture(autouse=True)
def fill_must_not_run(monkeypatch: pytest.MonkeyPatch) -> AiFillSpy:
    """AI fill is faked in every test; the default is a failure so a stray call is harmless."""
    spy = AiFillSpy()
    monkeypatch.setattr(plan_job, "ai_fill", spy)
    return spy


# --- the happy path ---


def test_a_full_library_becomes_a_ready_plan() -> None:
    h = make()
    result = h.run()
    assert result["status"] == "ready" and result["notes_source"] == "llm"
    assert result["ai_fill"] == {"runs": 0, "saved": 0, "failure": None}
    (saved,) = h.plans.ready
    assert [m.day for m in saved.meals] == list(range(7))
    assert len({m.recipe_id for m in saved.meals}) == 7
    assert 0 < saved.total_est_cents <= 20000
    assert saved.explanation == "Varied and cheap." and saved.notes_source == "llm"
    assert saved.solver == "cpsat" and saved.variety_score >= 7
    assert all(m.est_cost_cents is not None for m in saved.meals)
    assert sum(m.est_cost_cents or 0 for m in saved.meals) == saved.total_est_cents - 300
    assert h.plans.plans[h.plan_id][1].status == "ready"
    assert h.fill_sessions == [] and h.commits  # prices, then the plan


def test_the_notes_call_is_one_bounded_schema_call() -> None:
    h = make()
    h.run()
    (call,) = h.llm.calls
    assert call["name"] == "plan_notes" and call["user_id"] == USER
    assert call["schema"] is PLAN_NOTES_SCHEMA and call["max_tokens"] == 400
    assert call["user"].startswith("<plan>") and 0 < call["timeout"] <= 60


def test_leftover_links_notes_and_costs_are_saved() -> None:
    library = good_library(12)
    library[0] = recipe(
        0,
        ingredients=[line(FLOUR, "250")],
        yields_leftovers=True,
        leftover_servings=2,
        leftover_base_tag="roast_chicken",
    )
    solve = ScriptedSolve(crafted_week(library))
    notes = {
        "notes": [{"day": 1, "note": "Shred it."}, {"day": 3, "note": "Not a leftover day."}],
        "explanation": "A good week.",
    }
    h = make(recipes=library, llm=FakeNotesLLM(notes), solve=solve)
    h.run()
    (saved,) = h.plans.ready
    first, second, third = saved.meals[:3]
    assert first.leftover_from_day is None and first.transformation_note is None
    assert second.leftover_from_day == 0 and second.transformation_note == "Shred it."
    assert third.transformation_note is None
    assert saved.total_est_cents == 1300 and saved.explanation == "A good week."
    assert sum(m.est_cost_cents or 0 for m in saved.meals) == 1000
    assert "Tue: Dinner 1" in h.llm.calls[0]["user"]
    assert "leftover: roast chicken" in h.llm.calls[0]["user"]


def test_solver_inputs_follow_the_profile_and_prices() -> None:
    solve = ScriptedSolve(crafted_week(good_library()))
    profile = ProfileIn(household_size=3, zip="94110", cuisine_prefs=CuisinePrefs(liked=["thai"]))
    h = make(solve=solve, profile=profile, budget=12345)
    h.plans.perishable_ids = frozenset({FLOUR})
    h.run()
    (pool, kwargs), *_ = solve.calls
    assert len(pool.eligible) == 12
    assert kwargs["household_size"] == 3 and kwargs["budget_cents"] == 12345
    assert kwargs["liked_cuisines"] == frozenset({"thai"})
    assert kwargs["perishable"] == frozenset({FLOUR}) and kwargs["recover"] is True
    assert set(kwargs["quotes"]) == {FLOUR} and set(kwargs["catalog"]) == {FLOUR}
    assert h.quoter.asked == [[FLOUR]]


# --- a failed model call still gives a plan (acceptance) ---


@pytest.mark.parametrize(
    "error",
    [
        LLMUnavailable("down"),
        LLMTimeout("slow"),
        LLMSchemaError("bad json"),
        LLMBudgetExceeded("cap"),
        LLMFixtureMissing("no fixture"),
    ],
)
def test_a_failed_notes_call_still_returns_a_plan(error: LLMError) -> None:
    h = make(llm=FakeNotesLLM(error=error))
    result = h.run()
    assert result["status"] == "ready" and result["notes_source"] == "template"
    (saved,) = h.plans.ready
    assert saved.notes_source == "template" and len(saved.meals) == 7
    assert saved.explanation.startswith("Seven dinners across ")
    assert h.plans.plans[h.plan_id][1].status == "ready"


def test_a_hanging_notes_call_times_out_to_the_template(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plan_job, "PLAN_NOTES_TIMEOUT_SECONDS", 0.05)
    h = make(llm=FakeNotesLLM(GOOD_NOTES, delay=30))
    started = time.monotonic()
    assert h.run()["notes_source"] == "template"
    assert time.monotonic() - started < 10
    assert h.plans.ready[0].notes_source == "template"


def test_no_time_left_skips_the_notes_call(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plan_job, "JOB_BUDGET_SECONDS", 15.0)
    h = make()
    assert h.run()["notes_source"] == "template"
    assert h.llm.calls == []


# --- AI fill ---


def thin_library() -> list[RecipeOut]:
    return good_library(8)


def extras() -> list[RecipeOut]:
    return [recipe(i, ingredients=[line(FLOUR, "250")]) for i in range(8, 12)]


def fill_result(saved: list[RecipeOut]) -> AiFillResult:
    entries = [PoolRecipe(r.id, USER, r.cook_minutes, (FLOUR,)) for r in saved]
    return AiFillResult(saved=saved, pool_entries=entries, proposed=len(saved))


def test_a_thin_pool_runs_ai_fill_once_and_merges_the_recipes(fill_must_not_run: AiFillSpy) -> None:
    fill_must_not_run.results = [fill_result(extras())]
    solve = ScriptedSolve(crafted_week(good_library()))
    h = make(recipes=thin_library(), solve=solve)
    result = h.run()
    (call,) = fill_must_not_run.calls
    assert call["ctx"].cheap is False and call["user_id"] == USER
    assert call["repo"] is h.recipes
    assert call["existing_titles"] and call["profile"].user_id == USER
    assert result["ai_fill"] == {"runs": 1, "saved": 4, "failure": None}
    pool, _ = solve.calls[0]
    assert len(pool.eligible) == 12
    assert h.fill_commits == ["commit"] and len(h.commits) >= 2  # fill on its own session


def test_a_failed_ai_fill_does_not_stop_the_plan(fill_must_not_run: AiFillSpy) -> None:
    fill_must_not_run.results = [AiFillResult(failure="llm_unavailable")]
    h = make(recipes=thin_library())
    result = h.run()
    assert len(fill_must_not_run.calls) == 1
    assert result["status"] == "ready"
    assert result["ai_fill"] == {"runs": 1, "saved": 0, "failure": "llm_unavailable"}


def test_ai_fill_that_runs_out_of_time_saves_nothing_and_the_plan_is_ready(
    monkeypatch: pytest.MonkeyPatch, fill_must_not_run: AiFillSpy
) -> None:
    fill_must_not_run.delay = 30
    monkeypatch.setattr(plan_job, "AI_FILL_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(plan_job, "AI_FILL_MIN_SECONDS", 0.0)
    h = make(recipes=thin_library())
    result = h.run()
    assert h.fill_sessions == ["open"] and h.fill_commits == []  # its session was discarded
    assert len(h.plans.ready) == 1 and len(h.plans.ready[0].meals) == 7
    assert result["status"] == "ready" and result["ai_fill"]["failure"] == "timeout"
    assert result["ai_fill"]["runs"] == 0


def test_a_full_pool_never_calls_ai_fill(fill_must_not_run: AiFillSpy) -> None:
    make().run()
    assert fill_must_not_run.calls == []


def test_the_cheaper_retry_runs_ai_fill_again_then_solves_without_the_retry(
    fill_must_not_run: AiFillSpy,
) -> None:
    fill_must_not_run.results = [fill_result(extras())]
    solve = ScriptedSolve(
        infeasible(retry_with_ai_fill=True), infeasible(min_feasible_budget_cents=45000)
    )
    h = make(solve=solve)
    result = h.run()
    (call,) = fill_must_not_run.calls
    assert call["ctx"].cheap is True
    assert [c[1]["allow_ai_fill_retry"] for c in solve.calls] == [True, False]
    assert len(solve.calls[1][0].eligible) == 16
    assert result["status"] == "infeasible"
    (saved,) = h.plans.infeasible
    assert saved.reason == "over_budget" and saved.min_feasible_budget_cents == 45000


def test_too_little_time_skips_the_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plan_job, "JOB_BUDGET_SECONDS", 100.0)
    solve = ScriptedSolve(infeasible())
    make(solve=solve).run()
    assert [c[1]["allow_ai_fill_retry"] for c in solve.calls] == [False]


def test_the_retry_is_allowed_when_there_is_time() -> None:
    solve = ScriptedSolve(infeasible())
    make(solve=solve).run()
    assert [c[1]["allow_ai_fill_retry"] for c in solve.calls] == [True]


# --- infeasible plans ---


def test_too_few_recipes_is_infeasible_without_a_notes_call() -> None:
    h = make(recipes=good_library(3))
    result = h.run()
    assert result["status"] == "infeasible"
    (saved,) = h.plans.infeasible
    assert saved.reason == "too_few_recipes"
    assert "3 recipes" in saved.explanation and "needs 7" in saved.explanation
    assert h.llm.calls == []
    assert h.plans.plans[h.plan_id][1].status == "infeasible"


def test_over_budget_reports_the_cheapest_plan() -> None:
    h = make(budget=400)
    assert h.run()["status"] == "infeasible"
    (saved,) = h.plans.infeasible
    assert saved.reason == "over_budget"
    assert saved.min_feasible_budget_cents == 1300 or saved.feasible_budget_cents == 1300
    assert "$13.00" in saved.explanation
    assert h.llm.calls == []


def test_a_week_that_fits_no_rule_is_no_solution() -> None:
    h = make(solve=ScriptedSolve(infeasible()))
    h.run()
    assert h.plans.infeasible[0].reason == "no_solution"


def test_recipes_with_unpriced_ingredients_drop_out() -> None:
    h = make(priced=False)
    h.run()
    assert h.plans.infeasible[0].reason == "too_few_recipes"


# --- job edges ---


def test_a_plan_that_is_not_generating_is_left_alone() -> None:
    h = make(plan_status="ready")
    assert h.run() == {"plan_id": str(h.plan_id), "status": "ready"}
    assert h.llm.calls == [] and h.commits == [] and h.plans.ready == []


def test_a_missing_plan_is_permanent() -> None:
    h = make()
    with pytest.raises(PermanentJobError):
        h.run(payload={"plan_id": str(uuid.uuid4())})


def test_a_plan_of_another_user_is_not_found() -> None:
    h = make()
    with pytest.raises(PermanentJobError):
        h.run(user_id=uuid.uuid4())


def test_a_bad_payload_is_permanent() -> None:
    h = make()
    for payload in ({}, {"plan_id": "nope"}):
        with pytest.raises(PermanentJobError):
            h.run(payload=payload)
    with pytest.raises(PermanentJobError):
        h.run(user_id=None)


def test_a_missing_profile_is_permanent() -> None:
    h = make()
    h.deps.profiles = FakeProfileRepo(None)
    with pytest.raises(PermanentJobError):
        h.run()


def test_a_connection_error_is_transient() -> None:
    h = make()
    h.plans.fail_load = OperationalError("select 1", {}, Exception("connection lost"))
    with pytest.raises(TransientJobError):
        h.run()


# --- privacy ---


def test_logs_hold_counts_only() -> None:
    library = [
        recipe(i, title=f"Zorblax stew {i}", ingredients=[line(FLOUR, "250")]) for i in range(12)
    ]
    llm = FakeNotesLLM({"notes": [], "explanation": "SECRETEXPLANATION about Zorblax"})
    profile = ProfileIn(household_size=2, zip="90210", allergies=["peanut"], diet=["halal"])
    h = make(recipes=library, llm=llm, profile=profile, budget=20000)
    with structlog.testing.capture_logs() as logs:
        h.run()
        make(recipes=library[:3], profile=profile).run()
        make(llm=FakeNotesLLM(error=LLMUnavailable("down: SECRETERROR"))).run()
    assert logs, "expected the job to log something"
    dump = json.dumps(logs, default=str)
    for secret in ("Zorblax", "SECRETEXPLANATION", "SECRETERROR", "peanut", "halal", "90210"):
        assert secret not in dump
    assert str(USER) not in dump and "flour" not in dump
    events = {entry["event"] for entry in logs}
    assert {"plan_job_started", "pool_built", "solve_done", "notes_done", "plan_saved"} <= events


def test_ready_plan_meals_are_plain_writes() -> None:
    h = make()
    h.run()
    assert all(isinstance(m, PlanMealWrite) for m in h.plans.ready[0].meals)


# --- time and transactions ---


def test_the_solver_gets_a_total_time_limit_inside_the_reserve() -> None:
    solve = ScriptedSolve(crafted_week(good_library()))
    make(solve=solve).run()
    limit = solve.calls[0][1]["total_time_limit_seconds"]
    assert 1.0 <= limit <= plan_job.SOLVE_RESERVE_SECONDS


def test_the_transaction_is_ended_before_the_notes_call() -> None:
    h = make()
    seen: list[int] = []
    original = h.llm.call

    async def spy(**kwargs: Any) -> Any:
        seen.append(len(h.commits))
        return await original(**kwargs)

    h.llm.call = spy  # type: ignore[method-assign]
    h.run()
    assert seen and seen[0] == len(h.commits) - 1  # only the final write commits after it


def test_the_transaction_is_ended_before_ai_fill(
    monkeypatch: pytest.MonkeyPatch, fill_must_not_run: AiFillSpy
) -> None:
    h = make(recipes=thin_library())
    seen: list[int] = []

    async def spy(**kwargs: Any) -> Any:
        seen.append(len(h.commits))
        return await fill_must_not_run(**kwargs)

    monkeypatch.setattr(plan_job, "ai_fill", spy)
    h.run()
    assert seen == [1]


def test_price_batches_end_the_transaction_and_respect_the_deadline() -> None:
    from mise.pricing.deadline import DeadlinePriceProvider

    class Inner:
        def __init__(self, delay: float = 0) -> None:
            self.delay = delay
            self.calls = 0

        async def quote(self, ingredients: Any, zip3: str) -> Any:
            self.calls += 1
            await asyncio.sleep(self.delay)
            return [quote(FLOUR)]

    async def scenario() -> None:
        events: list[str] = []

        async def before() -> None:
            events.append("before")

        inner = Inner()
        ok = DeadlinePriceProvider(inner, lambda: 100.0, before=before)
        assert len(await ok.quote([], "000")) == 1 and events == ["before"]
        tight = DeadlinePriceProvider(inner, lambda: 1.0, before=before)
        assert await tight.quote([], "000") == [] and inner.calls == 1 and events == ["before"]
        slow = DeadlinePriceProvider(Inner(30), lambda: 100.0, min_seconds=0, max_seconds=0.05)
        assert await slow.quote([], "000") == []

    asyncio.run(scenario())
