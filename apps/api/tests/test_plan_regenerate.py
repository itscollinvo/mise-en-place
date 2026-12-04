"""Whole-week regeneration (JYR-33) in the plan job, with fakes for every dependency and the real
solver. The rule under test: the plan changes only when a new week was found and nothing the job
read has changed; every other ending leaves the plan exactly as it was."""

import uuid
from dataclasses import replace
from typing import Any

import pytest
from sqlalchemy.exc import OperationalError

from edit_fakes import PEANUT
from mise.db.plans import PlanRow
from mise.jobs.errors import PermanentJobError, TransientJobError
from mise.llm.errors import LLMUnavailable
from mise.planner.diet import CatalogIngredient
from mise.planner.solver import PlannedMeal, SolverKind, SolveStatus, WeekSolution
from mise.schemas.profile import ProfileIn
from plan_fakes import NOW, FakeNotesLLM, meal_row
from test_plan_job import (
    FLOUR,
    FLOUR_CATALOG,
    USER,
    AiFillSpy,
    Harness,
    ScriptedSolve,
    good_library,
    infeasible,
    make,
)
from test_planner_solver import line, recipe


def seed(
    h: Harness, library: list[Any], *, locked: tuple[int, ...] = (), link: bool = False
) -> PlanRow:
    """Make the harness's plan a ready one: recipes 0..6 on days 0..6, optionally day 1 reusing
    day 0's leftovers."""
    owner, row = h.plans.plans[h.plan_id]
    meals = [
        meal_row(
            d,
            recipe_id=library[d].id,
            title=library[d].title,
            cuisine=library[d].cuisine,
            locked=d in locked,
            servings=4 if (link and d == 0) else 2,
        )
        for d in range(7)
    ]
    if link:
        meals[1] = replace(
            meals[1], is_leftover_of=meals[0].id, leftover_from_day=0, transformation_note="Old."
        )
    row = replace(
        row,
        status="ready",
        meals=tuple(meals),
        total_est_cents=1300,
        explanation="Old explanation.",
        notes_source="llm",
        updated_at=NOW,
    )
    h.plans.plans[h.plan_id] = (owner, row)
    return row


def regenerate(h: Harness, **payload: Any) -> Any:
    row = h.plans.plans[h.plan_id][1]
    base = {
        "plan_id": str(h.plan_id),
        "mode": "regenerate",
        "base": row.updated_at.isoformat(),
        **payload,
    }
    return h.run(payload=base)


def unchanged(h: Harness, before: PlanRow) -> None:
    assert h.plans.plans[h.plan_id][1] == before
    assert h.plans.regenerated == [] and h.plans.ready == [] and h.plans.infeasible == []


def library_with_producer() -> list[Any]:
    lib = good_library(12)
    lib[0] = recipe(
        0,
        ingredients=[line(FLOUR, "250")],
        yields_leftovers=True,
        leftover_servings=2,
        leftover_base_tag="dough",
    )
    lib[1] = recipe(1, ingredients=[line(FLOUR, "250")], consumes_leftover_tag="dough")
    return lib


# --- applied ---


def test_a_regeneration_keeps_the_locked_dinners_and_replaces_the_rest() -> None:
    lib = good_library(12)
    h = make(recipes=lib)
    before = seed(h, lib, locked=(0, 4))
    result = regenerate(h)
    assert result["outcome"] == "applied" and result["status"] == "ready"
    (week,) = h.plans.regenerated
    by_day = {m.day: m for m in week.meals}
    assert by_day[0].recipe_id == lib[0].id and by_day[4].recipe_id == lib[4].id
    assert len({m.recipe_id for m in week.meals}) == 7 and week.total_est_cents <= 20000
    after = h.plans.plans[h.plan_id][1]
    assert after.status == "ready" and after.updated_at > before.updated_at
    assert {m.id for m in after.meals} == {m.id for m in before.meals}  # same rows, in place
    assert [m.locked for m in sorted(after.meals, key=lambda m: m.day)] == [
        True, False, False, False, True, False, False
    ]  # fmt: skip
    assert after.explanation == "Varied and cheap." and after.notes_source == "llm"
    assert h.plans.ready == [] and h.plans.infeasible == []  # not a new generation


def test_a_locked_leftover_dinner_keeps_its_producer_and_link() -> None:
    lib = library_with_producer()
    h = make(recipes=lib)
    seed(h, lib, locked=(1,), link=True)  # only the consumer is locked
    assert regenerate(h)["outcome"] == "applied"
    (week,) = h.plans.regenerated
    first, second = week.meals[:2]
    assert (first.recipe_id, second.recipe_id) == (lib[0].id, lib[1].id)
    assert second.leftover_from_day == 0 and first.servings == 4 and second.transformation_note
    row = h.plans.plans[h.plan_id][1]
    assert row.meals[1].locked and row.meals[1].is_leftover_of == row.meals[0].id


def test_a_regeneration_is_a_whole_plan_generation_with_the_same_model_calls() -> None:
    lib = good_library(12)
    h = make(recipes=lib)
    seed(h, lib)
    regenerate(h)
    (call,) = h.llm.calls  # one notes call, as in a first generation
    assert call["name"] == "plan_notes"
    assert h.quoter.asked  # prices were resolved through the same quoter
    assert h.commits  # and committed through the job's session


def test_a_thin_pool_gets_ai_fill_like_a_first_generation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import mise.planner.plan_job as plan_job

    spy = AiFillSpy()
    monkeypatch.setattr(plan_job, "ai_fill", spy)
    lib = good_library(9)
    h = make(recipes=lib)
    seed(h, lib, locked=(2,))
    assert regenerate(h)["outcome"] == "applied"
    assert len(spy.calls) == 1 and h.fill_sessions == ["open"]


def test_a_failed_notes_call_still_applies_the_week_with_template_notes() -> None:
    lib = good_library(12)
    h = make(recipes=lib, llm=FakeNotesLLM(error=LLMUnavailable("down")))
    seed(h, lib)
    assert regenerate(h)["notes_source"] == "template"
    assert h.plans.plans[h.plan_id][1].notes_source == "template"


# --- every ending that is not "applied" leaves the plan alone ---


def test_a_locked_dinner_the_profile_forbids_stops_before_any_model_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    nutty = good_library(12)
    nutty[3] = recipe(3, ingredients=[line(PEANUT, "50")])
    # The harness pool only knows flour: teach it the allergen.
    monkeypatch.setitem(
        FLOUR_CATALOG,
        PEANUT,
        CatalogIngredient(PEANUT, "peanut", "pantry_dry", frozenset({"peanut"})),
    )
    h = make(recipes=nutty, profile=ProfileIn(household_size=2, zip="10001", allergies=["peanut"]))
    before = seed(h, nutty, locked=(3,))
    assert regenerate(h)["outcome"] == "locked_ineligible"
    unchanged(h, before)
    assert h.llm.calls == [] and h.quoter.asked == [] and h.fill_sessions == []
    assert h.plans.plans[h.plan_id][1].meals[3].locked  # the lock is still there


def test_a_locked_dinner_whose_recipe_was_deleted_is_never_dropped() -> None:
    lib = good_library(12)
    h = make(recipes=lib)
    before = seed(h, lib, locked=(5,))
    del h.recipes.rows[lib[5].id]
    assert regenerate(h)["outcome"] == "locked_ineligible"
    unchanged(h, before)
    assert h.llm.calls == []


def test_a_locked_dinner_that_cannot_be_priced_is_not_dropped_either() -> None:
    lib = good_library(12)
    lib[5] = recipe(5, ingredients=[line(uuid.UUID(int=77), "50")])  # nobody can price this
    h = make(recipes=lib)
    before = seed(h, lib, locked=(5,))
    assert regenerate(h)["outcome"] == "locked_ineligible"
    unchanged(h, before)


def test_no_week_within_the_rules_keeps_the_current_plan() -> None:
    lib = good_library(12)
    h = make(recipes=lib, budget=300)  # nothing is left for groceries
    before = seed(h, lib)
    result = regenerate(h)
    assert result["outcome"] == "infeasible" and result["notes_source"] is None
    unchanged(h, before)
    # No notes call for a week that is not saved. (The cheaper-recipes retry of a first
    # generation is a model call the job still makes; it is part of the counted generation.)
    assert "plan_notes" not in [c["name"] for c in h.llm.calls]


def test_a_scripted_week_that_moves_a_lock_is_refused() -> None:
    lib = good_library(12)
    wrong = WeekSolution(
        SolveStatus.OPTIMAL,
        meals=tuple(PlannedMeal(d, lib[d + 1].id, 2, None) for d in range(7)),
        total_cost_cents=1300,
        solver=SolverKind.CPSAT,
    )
    h = make(recipes=lib, solve=ScriptedSolve(wrong))
    before = seed(h, lib, locked=(0,))
    assert regenerate(h)["outcome"] == "locked_ineligible"
    unchanged(h, before)


def test_the_solver_is_given_the_locks() -> None:
    lib = good_library(12)
    solve = ScriptedSolve(infeasible())
    h = make(recipes=lib, solve=solve)
    seed(h, lib, locked=(2,), link=False)
    regenerate(h)
    (_, kwargs), *_ = solve.calls
    assert set(kwargs["locked"]) == {2} and kwargs["locked"][2].recipe_id == lib[2].id


def test_a_plan_edited_since_it_was_queued_is_left_alone() -> None:
    lib = good_library(12)
    h = make(recipes=lib)
    before = seed(h, lib)
    result = h.run(
        payload={
            "plan_id": str(h.plan_id),
            "mode": "regenerate",
            "base": NOW.replace(year=2020).isoformat(),
        }
    )
    assert result["outcome"] == "stale"
    unchanged(h, before)
    assert h.llm.calls == [] and h.quoter.asked == []  # it never started the real work


def test_an_edit_that_lands_during_the_job_wins() -> None:
    lib = good_library(12)
    h = make(recipes=lib)
    before = seed(h, lib)

    def other_tab() -> None:
        row = h.plans.plans[h.plan_id][1]
        meals = tuple(replace(m, locked=True) if m.day == 2 else m for m in row.meals)
        h.plans._put(USER, row, meals=meals, updated_at=h.plans._tick())

    h.plans.between = other_tab
    result = regenerate(h)
    assert result["outcome"] == "stale"
    after = h.plans.plans[h.plan_id][1]
    assert h.plans.regenerated == [] and after.explanation == before.explanation
    assert after.meals[2].locked  # the newer edit survived
    assert [m.recipe_id for m in after.meals] == [m.recipe_id for m in before.meals]


def test_a_profile_changed_during_the_job_blocks_the_write() -> None:
    lib = good_library(12)
    h = make(recipes=lib)
    before = seed(h, lib)
    h.plans.profile_updated_at = NOW  # the version the job read
    h.plans.between = lambda: setattr(h.plans, "profile_updated_at", NOW.replace(year=2031))
    assert regenerate(h)["outcome"] == "stale"
    unchanged(h, before)


def test_a_locked_recipe_edited_during_the_job_blocks_the_write() -> None:
    lib = good_library(12)
    h = make(recipes=lib)
    before = seed(h, lib, locked=(0,))  # the locked recipe is always in the new week
    versions = {r.id: r.updated_at for r in lib}
    h.plans.recipe_versions = versions
    h.plans.between = lambda: versions.update({lib[0].id: NOW.replace(year=2031)})
    assert regenerate(h)["outcome"] == "stale"
    unchanged(h, before)


def test_a_solver_crash_fails_the_job_and_keeps_the_plan() -> None:
    lib = good_library(12)

    def boom(*args: Any, **kwargs: Any) -> WeekSolution:
        raise RuntimeError("solver exploded")

    h = make(recipes=lib, solve=boom)
    before = seed(h, lib)
    with pytest.raises(RuntimeError, match="exploded"):
        regenerate(h)
    unchanged(h, before)


def test_a_database_failure_is_transient_and_keeps_the_plan() -> None:
    lib = good_library(12)
    h = make(recipes=lib)
    before = seed(h, lib)
    h.plans.fail_load = OperationalError("select", {}, Exception("connection lost"))
    with pytest.raises(TransientJobError):
        regenerate(h)
    h.plans.fail_load = None
    unchanged(h, before)


def test_a_plan_that_is_no_longer_ready_is_skipped() -> None:
    lib = good_library(12)
    h = make(recipes=lib)
    before = seed(h, lib)
    owner, row = h.plans.plans[h.plan_id]
    archived = replace(row, status="archived")
    h.plans.plans[h.plan_id] = (owner, archived)
    assert regenerate(h)["outcome"] == "skipped"
    assert h.plans.plans[h.plan_id][1] == archived != before
    assert h.llm.calls == []


def test_a_missing_plan_or_profile_is_a_permanent_failure() -> None:
    lib = good_library(12)
    h = make(recipes=lib)
    seed(h, lib)
    h.deps.profiles.profile = None  # type: ignore[attr-defined]
    with pytest.raises(PermanentJobError, match="profile"):
        regenerate(h)
    gone = make(recipes=lib)
    seed(gone, lib)
    del gone.plans.plans[gone.plan_id]
    with pytest.raises(PermanentJobError, match="plan not found"):
        gone.run(payload={"plan_id": str(gone.plan_id), "mode": "regenerate"})


def test_an_ordinary_generation_is_unchanged_by_the_regeneration_path() -> None:
    h = make()
    result = h.run()
    assert result["status"] == "ready" and "outcome" not in result
    assert len(h.plans.ready) == 1 and h.plans.regenerated == []


def test_regeneration_does_not_take_a_second_quota_unit_in_the_job() -> None:
    # The quota is taken when the request is queued; the job itself never touches the counter.
    lib = good_library(12)
    h = make(recipes=lib)
    seed(h, lib)
    regenerate(h)
    assert h.plans.counts == {}
