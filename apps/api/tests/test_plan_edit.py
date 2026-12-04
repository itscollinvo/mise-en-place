"""Plan edits (JYR-33) without a database: the pure helpers, then the service over fakes with
the real solver. The service never gets an LLM, so these also show that nothing here needs one."""

import asyncio
import uuid
from dataclasses import replace
from decimal import Decimal

import pytest

from edit_fakes import OTHER, PEANUT, USER, make_edit, make_library
from mise.db.plans import EditMeal, PlanEditError
from mise.planner.plan_edit import (
    can_feed,
    pinned_recipes,
    regeneration_locks,
    swap_setup,
)
from mise.planner.solver import LockedMeal
from mise.pricing.provider import NoProvider
from mise.pricing.service import PriceService
from mise.schemas.profile import ProfileIn
from plan_fakes import NOW
from price_fakes import FakePriceRepo, ing
from test_planner_solver import FLOUR, OIL, line

LIB = make_library()


def rid(i: int) -> uuid.UUID:
    return LIB[i].id


def meals(links: dict[int, int] | None = None, locked: tuple[int, ...] = ()) -> list[EditMeal]:
    """Seven EditMeals for recipes 0..6; `links` maps a consumer day to its producer day."""
    ids = [uuid.UUID(int=500 + d) for d in range(7)]
    links = links or {}
    return [
        EditMeal(
            ids[d],
            d,
            rid(d),
            2,
            d in locked,
            ids[links[d]] if d in links else None,
            links.get(d),
        )
        for d in range(7)
    ]


# --- pure helpers ---


def test_regeneration_locks_keep_locked_dinners_and_their_links() -> None:
    week = meals({1: 0}, locked=(1, 4))
    assert regeneration_locks(week) == {
        1: LockedMeal(rid(1), leftover_of=rid(0)),
        4: LockedMeal(rid(4)),
    }
    # The producer of a locked leftover dinner is pinned too, even though it is not locked.
    assert pinned_recipes(week) == {0: rid(0), 1: rid(1), 4: rid(4)}
    assert regeneration_locks(meals()) == {} and pinned_recipes(meals()) == {}


def test_swap_setup_fixes_every_other_day_and_keeps_their_links() -> None:
    week = meals({1: 0})
    setup = swap_setup(week, 3)
    assert set(setup.locks) == {0, 1, 2, 4, 5, 6} and setup.fixed[1] == rid(1)
    assert setup.locks[1] == LockedMeal(rid(1), leftover_of=rid(0))
    assert setup.locks[2] == LockedMeal(rid(2))
    assert setup.free_dependent is None and setup.locked_dependent is None


def test_swap_setup_frees_an_unlocked_dependent_and_pins_a_locked_one() -> None:
    free = swap_setup(meals({1: 0}), 0)
    assert free.free_dependent == 1 and free.locked_dependent is None and 1 not in free.locks
    pinned = swap_setup(meals({1: 0}, locked=(1,)), 0)
    assert pinned.free_dependent is None and pinned.locked_dependent == 1
    assert pinned.locks[1] == LockedMeal(rid(1), reuses_leftover=True)
    # Swapping the consumer itself leaves its producer fixed and open to no link change.
    consumer = swap_setup(meals({1: 0}), 1)
    assert consumer.locks[0] == LockedMeal(rid(0)) and consumer.free_dependent is None


def test_can_feed_needs_a_full_households_leftovers_and_the_same_tag() -> None:
    producer, consumer = LIB[0], LIB[1]
    assert can_feed(producer, consumer, 2)
    assert not can_feed(producer, consumer, 3)  # two leftover servings are short of three
    assert not can_feed(LIB[2], consumer, 2)  # does not yield leftovers
    assert not can_feed(producer, LIB[2], 2)  # the consumer wants nothing
    assert not can_feed(producer.model_copy(update={"leftover_base_tag": "rice"}), consumer, 2)


# --- alternatives ---


def alt_ids(found: object) -> list[uuid.UUID]:
    return [a.recipe.id for a in found.items]  # type: ignore[attr-defined]


def test_three_alternatives_keep_the_rest_of_the_week_and_the_budget() -> None:
    e = make_edit(link=False)
    found = e.run(e.service.alternatives(USER, e.plan_id, e.meal(6).id))
    assert len(found.items) == 3
    # Day 6's neighbor is Mexican and the week needs four cuisines: 7, 8, 10 or 11 fit, 9 not.
    assert set(alt_ids(found)) <= {rid(7), rid(8), rid(10), rid(11)}
    assert len(set(alt_ids(found))) == 3 and rid(6) not in alt_ids(found)
    for item in found.items:
        assert (
            item.solution.total_cost_cents is not None and item.solution.total_cost_cents <= 20000
        )
        assert [m.recipe_id for m in item.solution.meals[:6]] == e.recipe_ids()[:6]
        assert item.dependent is None
    assert found.plan_updated_at == e.row().updated_at and found.current_total_cents == 1300
    assert e.row().updated_at == found.plan_updated_at  # reading changes nothing


def test_alternatives_respect_the_variety_rules_the_plan_already_had() -> None:
    strict = make_edit(link=False)
    found = strict.run(strict.service.alternatives(USER, strict.plan_id, strict.meal(3).id))
    # Mexican (9) would leave three cuisines, and 8 and 10 repeat a neighbor's cuisine.
    assert set(alt_ids(found)) == {rid(7), rid(11)}

    loose = make_edit(link=False, relaxed=("texture_minimum", "cuisine_minimum"))
    found = loose.run(loose.service.alternatives(USER, loose.plan_id, loose.meal(3).id))
    assert rid(9) in alt_ids(found)
    nine = next(a for a in found.items if a.recipe.id == rid(9))
    assert {c.value for c in nine.solution.relaxed_constraints} <= {
        "texture_minimum",
        "cuisine_minimum",
    }


def test_a_recipe_over_budget_is_not_offered() -> None:
    heavy = make_library(r10={"ingredients": [line(FLOUR, "3000")]})
    # 2000 g of flour is two packages: $10 plus the $3 allowance fills the $13 budget exactly.
    e = make_edit(library=heavy, budget=1300, link=False)
    found = e.run(e.service.alternatives(USER, e.plan_id, e.meal(6).id))
    assert set(alt_ids(found)) == {rid(7), rid(8), rid(11)}  # 10 would need five packages
    assert all(a.solution.total_cost_cents <= 1300 for a in found.items)
    with pytest.raises(PlanEditError) as refused:
        e.run(e.service.swap(USER, e.plan_id, e.meal(6).id, rid(10), None))
    assert refused.value.code == "swap_infeasible"
    assert e.recipe_ids() == [r.id for r in heavy[:7]]


def test_no_alternative_fits_is_an_empty_list_not_an_error() -> None:
    e = make_edit(link=False, budget=1300, library=make_library(n=7))
    found = e.run(e.service.alternatives(USER, e.plan_id, e.meal(2).id))
    assert found.items == []


def test_alternatives_for_a_producer_say_what_happens_to_its_dependent() -> None:
    e = make_edit()
    found = e.run(e.service.alternatives(USER, e.plan_id, e.meal(0).id))
    assert found.items and all(a.dependent is not None for a in found.items)
    assert all(a.dependent[0] == 1 for a in found.items)  # type: ignore[index]
    producers = [a for a in found.items if a.recipe.id == rid(8)]
    # Another dough producer keeps the leftover dinner.
    assert not producers or producers[0].dependent[1].id == rid(1)  # type: ignore[index]


def test_alternatives_refuse_a_locked_dinner() -> None:
    e = make_edit(locked=(3,))
    with pytest.raises(PlanEditError) as refused:
        e.run(e.service.alternatives(USER, e.plan_id, e.meal(3).id))
    assert refused.value.code == "meal_locked"


def test_alternatives_use_cached_prices_and_never_the_model() -> None:
    # The router builds the quoter on NoProvider: a price nobody cached stays unpriced.
    repo = FakePriceRepo([ing(2, "flour", package_size=Decimal(1000), package_unit="g")])
    service = PriceService(repo, NoProvider())
    assert asyncio.run(service.quote(USER, [FLOUR], "100")) == [] and repo.saved == []


# --- swap ---


def test_swap_replaces_one_dinner_and_recomputes_cost_and_explanation() -> None:
    e = make_edit(link=False, locked=(0, 5))
    before = e.row()
    e.run(e.service.swap(USER, e.plan_id, e.meal(3).id, rid(7), None))
    after = e.row()
    ids = e.recipe_ids()
    assert ids[3] == rid(7) and ids[:3] + ids[4:] == [r.id for r in LIB[:3] + LIB[4:7]]
    assert [m.locked for m in sorted(after.meals, key=lambda m: m.day)] == [
        True, False, False, False, False, True, False
    ]  # fmt: skip
    assert after.updated_at > before.updated_at
    # Deterministic text, not the old model text; costs add up to the stored total.
    assert after.explanation != before.explanation and "Old model" not in after.explanation
    assert after.notes_source == "template" and after.solver in ("cpsat", "greedy")
    assert after.total_est_cents == 1300
    assert sum(m.est_cost_cents or 0 for m in after.meals) == after.total_est_cents - 300
    assert {m.id for m in after.meals} == {m.id for m in before.meals}  # rows keep their ids
    assert after.meals[3].title == "Dinner 7"


def test_swap_needs_the_recipe_to_be_new_to_the_week_and_the_callers_own() -> None:
    e = make_edit(link=False)
    target = e.meal(3).id

    def refused(recipe_id: uuid.UUID) -> str:
        with pytest.raises(PlanEditError) as exc:
            e.run(e.service.swap(USER, e.plan_id, target, recipe_id, None))
        return exc.value.code

    assert refused(rid(2)) == "recipe_in_plan"
    assert refused(rid(3)) == "recipe_in_plan"
    assert refused(uuid.uuid4()) == "recipe_not_found"
    other = next(r for _, (owner, r) in e.recipes.rows.items() if owner == OTHER)
    assert refused(other.id) == "recipe_not_found"  # never reveals that it exists
    assert e.recipe_ids() == [r.id for r in LIB[:7]]


def test_swap_refuses_a_recipe_the_profile_does_not_allow() -> None:
    nutty = make_library(r7={"ingredients": [line(PEANUT, "50")]})
    e = make_edit(
        library=nutty, link=False, profile=ProfileIn(household_size=2, allergies=["peanut"])
    )
    with pytest.raises(PlanEditError) as refused:
        e.run(e.service.swap(USER, e.plan_id, e.meal(3).id, rid(7), None))
    assert refused.value.code == "recipe_not_allowed"
    found = e.run(e.service.alternatives(USER, e.plan_id, e.meal(3).id))
    assert rid(7) not in alt_ids(found)


def test_swap_refuses_a_recipe_without_a_price() -> None:
    mystery = make_library(r7={"ingredients": [line(OIL, "50")]})
    e = make_edit(library=mystery, link=False)  # nobody has quoted oil
    with pytest.raises(PlanEditError) as refused:
        e.run(e.service.swap(USER, e.plan_id, e.meal(3).id, rid(7), None))
    assert refused.value.code == "recipe_unpriced"
    assert all("oil" not in str(a) for a in e.quoter.asked)  # asked the cache, never a model


def test_a_locked_dinner_cannot_be_swapped() -> None:
    e = make_edit(locked=(3,))
    with pytest.raises(PlanEditError) as refused:
        e.run(e.service.swap(USER, e.plan_id, e.meal(3).id, rid(7), None))
    assert refused.value.code == "meal_locked" and e.recipe_ids()[3] == rid(3)


def test_swapping_a_producer_resolves_its_unlocked_dependent() -> None:
    e = make_edit()
    day1 = e.meal(1)
    assert day1.leftover_from_day == 0 and e.meal(0).servings == 4
    e.run(e.service.swap(USER, e.plan_id, e.meal(0).id, rid(9), None))  # a plain Mexican dinner
    ids = e.recipe_ids()
    assert ids[0] == rid(9)
    assert ids[2:] == [r.id for r in LIB[2:7]]  # the rest of the week is untouched
    assert ids[1] != rid(1)  # Mexican twice in a row would break the cuisine rule
    after1 = e.meal(1)
    assert after1.is_leftover_of is None and after1.leftover_from_day is None
    assert after1.transformation_note is None  # no stale note for a dinner that is not leftovers
    assert e.meal(0).servings == 2  # nothing to cook extra for any more
    assert e.row().notes_source == "template"


def test_swapping_a_producer_for_another_producer_keeps_the_leftover_dinner() -> None:
    e = make_edit()
    e.run(e.service.swap(USER, e.plan_id, e.meal(0).id, rid(8), None))
    assert e.recipe_ids()[:2] == [rid(8), rid(1)]
    assert e.meal(1).leftover_from_day == 0 and e.meal(0).servings == 4
    assert e.meal(1).is_leftover_of == e.meal(0).id
    note = e.meal(1).transformation_note
    assert note and "Dinner 8" in note and "Old model" not in note


def test_a_locked_dependent_blocks_a_swap_that_would_break_its_link() -> None:
    e = make_edit(locked=(1,))
    with pytest.raises(PlanEditError) as refused:
        e.run(e.service.swap(USER, e.plan_id, e.meal(0).id, rid(9), None))
    assert refused.value.code == "locked_dependent" and "Tuesday" in (refused.value.message or "")
    assert e.recipe_ids() == [r.id for r in LIB[:7]] and e.meal(1).locked
    # A producer that makes the same leftovers is fine, and the lock and link survive.
    e.run(e.service.swap(USER, e.plan_id, e.meal(0).id, rid(8), None))
    assert e.meal(1).locked and e.meal(1).recipe_id == rid(1) and e.meal(1).leftover_from_day == 0
    assert e.meal(0).recipe_id == rid(8)


def test_locks_are_never_dropped_by_a_swap() -> None:
    e = make_edit(locked=(1, 2, 4, 5))
    e.run(e.service.swap(USER, e.plan_id, e.meal(3).id, rid(7), None))
    assert [m.locked for m in sorted(e.row().meals, key=lambda m: m.day)] == [
        False, True, True, False, True, True, False
    ]  # fmt: skip
    assert e.recipe_ids()[1:3] == [rid(1), rid(2)] and e.recipe_ids()[4:6] == [rid(4), rid(5)]


def test_a_swap_can_replace_a_dinner_the_profile_no_longer_allows() -> None:
    # Dinner 3 now has a peanut and the user is allergic: it cannot stay, but it can be swapped.
    nutty = make_library(r3={"ingredients": [line(PEANUT, "50")]})
    e = make_edit(
        library=nutty, link=False, profile=ProfileIn(household_size=2, allergies=["peanut"])
    )
    found = e.run(e.service.alternatives(USER, e.plan_id, e.meal(3).id))
    assert found.items
    e.run(e.service.swap(USER, e.plan_id, e.meal(3).id, rid(7), None))
    assert e.recipe_ids()[3] == rid(7)


def test_a_plan_that_holds_a_disallowed_dinner_elsewhere_asks_for_a_regeneration() -> None:
    nutty = make_library(r3={"ingredients": [line(PEANUT, "50")]})
    e = make_edit(
        library=nutty, link=False, profile=ProfileIn(household_size=2, allergies=["peanut"])
    )
    for call in (
        e.service.swap(USER, e.plan_id, e.meal(5).id, rid(7), None),
        e.service.alternatives(USER, e.plan_id, e.meal(5).id),
    ):
        with pytest.raises(PlanEditError) as refused:
            e.run(call)
        assert refused.value.code == "plan_outdated"
    assert e.recipe_ids()[5] == rid(5)


def test_a_plan_with_an_unpriced_dinner_asks_for_a_regeneration() -> None:
    mystery = make_library(r5={"ingredients": [line(OIL, "50")]})
    e = make_edit(library=mystery, link=False)
    with pytest.raises(PlanEditError) as refused:
        e.run(e.service.swap(USER, e.plan_id, e.meal(3).id, rid(7), None))
    assert refused.value.code == "prices_unavailable"


# --- ownership, status and versions ---


def test_other_users_get_not_found_for_every_edit() -> None:
    e = make_edit()
    meal = e.meal(3).id
    calls = (
        e.service.set_locked(OTHER, e.plan_id, meal, True, None),
        e.service.alternatives(OTHER, e.plan_id, meal),
        e.service.swap(OTHER, e.plan_id, meal, rid(7), None),
        e.service.regenerate(OTHER, e.plan_id, NOW.date(), 5),
    )
    for call in calls:
        with pytest.raises(PlanEditError) as refused:
            e.run(call)
        assert refused.value.code == "not_found"
    assert e.row().updated_at == NOW and not e.plans.jobs and not e.plans.counts


def test_a_meal_of_another_plan_is_not_found() -> None:
    e = make_edit()
    for call in (
        e.service.set_locked(USER, e.plan_id, uuid.uuid4(), True, None),
        e.service.alternatives(USER, e.plan_id, uuid.uuid4()),
        e.service.swap(USER, e.plan_id, uuid.uuid4(), rid(7), None),
    ):
        with pytest.raises(PlanEditError) as refused:
            e.run(call)
        assert refused.value.code == "not_found"


@pytest.mark.parametrize("status", ["generating", "infeasible", "archived", "draft"])
def test_only_a_ready_or_active_plan_can_be_edited(status: str) -> None:
    e = make_edit(status=status)
    for call in (
        e.service.set_locked(USER, e.plan_id, e.meal(3).id, True, None),
        e.service.alternatives(USER, e.plan_id, e.meal(3).id),
        e.service.swap(USER, e.plan_id, e.meal(3).id, rid(7), None),
        e.service.regenerate(USER, e.plan_id, NOW.date(), 5),
    ):
        with pytest.raises(PlanEditError) as refused:
            e.run(call)
        assert refused.value.code == "not_editable"


def test_an_active_plan_can_be_edited_and_stays_active() -> None:
    e = make_edit(status="active", link=False)
    e.run(e.service.swap(USER, e.plan_id, e.meal(3).id, rid(7), None))
    assert e.row().status == "active" and e.recipe_ids()[3] == rid(7)


def test_lock_and_unlock_change_the_version_only_when_something_changes() -> None:
    e = make_edit()
    meal = e.meal(2).id
    e.run(e.service.set_locked(USER, e.plan_id, meal, True, None))
    locked_at = e.row().updated_at
    assert e.meal(2).locked and locked_at > NOW
    e.run(e.service.set_locked(USER, e.plan_id, meal, True, None))  # already locked
    assert e.row().updated_at == locked_at
    e.run(e.service.set_locked(USER, e.plan_id, meal, False, locked_at))
    assert not e.meal(2).locked and e.row().updated_at > locked_at


def test_an_out_of_date_version_is_a_conflict() -> None:
    e = make_edit(link=False)
    old = e.row().updated_at
    e.run(e.service.set_locked(USER, e.plan_id, e.meal(1).id, True, None))
    for call in (
        e.service.set_locked(USER, e.plan_id, e.meal(2).id, True, old),
        e.service.swap(USER, e.plan_id, e.meal(3).id, rid(7), old),
    ):
        with pytest.raises(PlanEditError) as refused:
            e.run(call)
        assert refused.value.code == "stale"
    assert not e.meal(2).locked and e.recipe_ids()[3] == rid(3)


def test_an_edit_that_races_another_writes_nothing() -> None:
    # Another tab locks a dinner after this swap has read and solved: the swap is refused.
    e = make_edit(link=False)

    def other_tab() -> None:
        row = e.row()
        meals = tuple(replace(m, locked=True) if m.day == 5 else m for m in row.meals)
        e.plans._put(USER, row, meals=meals, updated_at=e.plans._tick())

    e.plans.between = other_tab
    with pytest.raises(PlanEditError) as refused:
        e.run(e.service.swap(USER, e.plan_id, e.meal(3).id, rid(7), None))
    assert refused.value.code == "stale"
    assert e.recipe_ids() == [r.id for r in LIB[:7]] and e.meal(5).locked
    assert not e.plans.replaced


def test_a_recipe_or_profile_changed_during_the_solve_is_a_conflict() -> None:
    e = make_edit(link=False)
    # The chosen recipe is edited after this swap read it (its version moves).
    e.plans.recipe_versions = {r.id: r.updated_at for r in e.library}
    e.plans.between = lambda: e.plans.recipe_versions.update({rid(7): NOW.replace(year=2030)})  # type: ignore[union-attr]
    with pytest.raises(PlanEditError) as refused:
        e.run(e.service.swap(USER, e.plan_id, e.meal(3).id, rid(7), None))
    assert refused.value.code == "stale" and e.recipe_ids()[3] == rid(3)

    f = make_edit(link=False)
    f.plans.profile_updated_at = NOW  # the profile's version when the swap read it
    f.plans.between = lambda: setattr(f.plans, "profile_updated_at", NOW.replace(year=2030))
    with pytest.raises(PlanEditError) as refused:
        f.run(f.service.swap(USER, f.plan_id, f.meal(3).id, rid(7), None))
    assert refused.value.code == "stale" and f.recipe_ids()[3] == rid(3)


def test_a_dinner_whose_recipe_was_deleted_is_not_a_candidate() -> None:
    e = make_edit(link=False)
    del e.recipes.rows[rid(7)]
    with pytest.raises(PlanEditError) as refused:
        e.run(e.service.swap(USER, e.plan_id, e.meal(3).id, rid(7), None))
    assert refused.value.code == "recipe_not_found"


def test_edits_wait_while_a_regeneration_runs() -> None:
    e = make_edit()
    e.run(e.service.regenerate(USER, e.plan_id, NOW.date(), 5))
    for call in (
        e.service.set_locked(USER, e.plan_id, e.meal(3).id, True, None),
        e.service.alternatives(USER, e.plan_id, e.meal(3).id),
        e.service.swap(USER, e.plan_id, e.meal(3).id, rid(7), None),
    ):
        with pytest.raises(PlanEditError) as refused:
            e.run(call)
        assert refused.value.code == "regenerating"


# --- regeneration requests ---


def test_regenerate_queues_one_job_and_counts_one_generation() -> None:
    e = make_edit()
    first = e.run(e.service.regenerate(USER, e.plan_id, NOW.date(), 5))
    again = e.run(e.service.regenerate(USER, e.plan_id, NOW.date(), 5))
    assert first is not None and again == first  # the same job, not a second one
    assert len(e.plans.jobs) == 1 and e.plans.counts[USER, NOW.date()] == 1
    job = e.plans.jobs[0]
    assert job["payload"]["mode"] == "regenerate" and job["payload"]["plan_id"] == str(e.plan_id)
    assert e.plans.counts == {(USER, NOW.date()): 1}
    # Once it has finished, a new request is a new job and a second generation.
    e.plans.finish_job(job["id"], "succeeded", "applied")
    e.run(e.service.regenerate(USER, e.plan_id, NOW.date(), 5))
    assert len(e.plans.jobs) == 2 and e.plans.counts[USER, NOW.date()] == 2


def test_regenerate_stops_at_the_daily_limit() -> None:
    e = make_edit()
    e.plans.counts[USER, NOW.date()] = 5
    assert e.run(e.service.regenerate(USER, e.plan_id, NOW.date(), 5)) is None
    assert not e.plans.jobs and e.plans.counts[USER, NOW.date()] == 5
    # A job already in flight is returned even at the limit: it costs nothing.
    e.plans.counts[USER, NOW.date()] = 4
    started = e.run(e.service.regenerate(USER, e.plan_id, NOW.date(), 5))
    assert started is not None
    assert e.run(e.service.regenerate(USER, e.plan_id, NOW.date(), 5)) == started


def test_regenerate_refuses_a_locked_dinner_the_profile_no_longer_allows() -> None:
    nutty = make_library(r3={"ingredients": [line(PEANUT, "50")]})
    e = make_edit(
        library=nutty, locked=(3,), profile=ProfileIn(household_size=2, allergies=["peanut"])
    )
    with pytest.raises(PlanEditError) as refused:
        e.run(e.service.regenerate(USER, e.plan_id, NOW.date(), 5))
    assert refused.value.code == "locked_meal_ineligible"
    assert "Thursday" in (refused.value.message or "")
    # The lock is still there, no job was queued and no generation was used.
    assert e.meal(3).locked and not e.plans.jobs and not e.plans.counts
    # Unlocked, the same plan can regenerate (the job will replace that dinner).
    unlocked = make_edit(library=nutty, profile=ProfileIn(household_size=2, allergies=["peanut"]))
    assert unlocked.run(unlocked.service.regenerate(USER, unlocked.plan_id, NOW.date(), 5))


def test_regenerate_refuses_when_a_locked_dinners_producer_is_gone() -> None:
    e = make_edit(locked=(1,))
    del e.recipes.rows[rid(0)]  # the unlocked producer of locked dinner 1
    with pytest.raises(PlanEditError) as refused:
        e.run(e.service.regenerate(USER, e.plan_id, NOW.date(), 5))
    assert refused.value.code == "locked_meal_ineligible"
    assert "Monday" in (refused.value.message or "")


def test_edits_make_no_model_call_and_leave_unrelated_rows_alone() -> None:
    e = make_edit(link=False)
    before = {m.day: m for m in e.row().meals}
    e.run(e.service.swap(USER, e.plan_id, e.meal(6).id, rid(7), None))
    after = {m.day: m for m in e.row().meals}
    for day in range(6):
        assert replace(after[day], est_cost_cents=0) == replace(before[day], est_cost_cents=0)
    assert e.quoter.asked  # the cached quotes were consulted
    assert e.plans.reads_ended == 1  # the read transaction ended before the solve


@pytest.mark.parametrize(
    ("day", "locked", "link"),
    [(0, (), True), (0, (1,), True), (1, (), True), (3, (), False), (6, (4,), False)],
)
def test_every_listed_alternative_can_be_swapped_in(
    day: int, locked: tuple[int, ...], link: bool
) -> None:
    """What the list offers, the swap accepts, and applying it gives that week."""
    e = make_edit(locked=locked, link=link)
    found = e.run(e.service.alternatives(USER, e.plan_id, e.meal(day).id))
    assert found.items, "the scenario should have alternatives"
    for item in found.items:
        fresh = make_edit(locked=locked, link=link)
        fresh.run(fresh.service.swap(USER, fresh.plan_id, fresh.meal(day).id, item.recipe.id, None))
        ids = fresh.recipe_ids()
        assert ids[day] == item.recipe.id
        for kept in range(7):
            keeps = kept != day and (item.dependent is None or kept != item.dependent[0])
            if keeps:
                assert ids[kept] == LIB[kept].id
        assert len(set(ids)) == 7
        assert [m.locked for m in sorted(fresh.row().meals, key=lambda m: m.day)] == [
            d in locked for d in range(7)
        ]


def test_a_producer_can_be_swapped_for_the_recipe_its_dependent_used() -> None:
    # Recipe 1 (the leftover dinner on day 1) is a valid pick for day 0: day 1 is re-solved.
    e = make_edit(relaxed=("texture_minimum", "cuisine_minimum", "cuisine_adjacency"))
    e.run(e.service.swap(USER, e.plan_id, e.meal(0).id, rid(1), None))
    ids = e.recipe_ids()
    assert ids[0] == rid(1) and ids[1] != rid(1) and len(set(ids)) == 7
    assert e.meal(1).is_leftover_of is None
