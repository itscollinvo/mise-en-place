"""Plan-edit endpoints over fakes: wiring, error codes, owner isolation, the daily limit, and what
`GET /v1/plans/{id}` says about a regeneration. The service and solver are real."""

import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from edit_fakes import OTHER, USER, Edit, make_edit, make_library
from mise.auth import current_user
from mise.db.plans import get_plan_repo
from mise.main import create_app
from mise.routers.plans import get_edit_service
from plan_fakes import NOW

LIB = make_library()


def client_for(e: Edit, user: uuid.UUID = USER) -> TestClient:
    app = create_app()
    app.dependency_overrides[current_user] = lambda: str(user)
    app.dependency_overrides[get_plan_repo] = lambda: e.plans
    app.dependency_overrides[get_edit_service] = lambda: e.service
    return TestClient(app)


def path(e: Edit, day: int, tail: str = "") -> str:
    return f"/v1/plans/{e.plan_id}/meals/{e.meal(day).id}{tail}"


def error(r: object) -> tuple[int, str]:
    return r.status_code, r.json()["error"]["code"]  # type: ignore[attr-defined]


# --- lock ---


def test_lock_and_unlock_return_the_plan_with_a_new_version() -> None:
    e = make_edit(link=False)
    client = client_for(e)
    r = client.patch(path(e, 2), json={"locked": True})
    assert r.status_code == 200
    body = r.json()
    assert [m["locked"] for m in body["meals"]] == [False, False, True, False, False, False, False]
    assert body["updated_at"] != NOW.isoformat().replace("+00:00", "Z")
    r = client.patch(path(e, 2), json={"locked": False, "expected_updated_at": body["updated_at"]})
    assert r.status_code == 200 and not any(m["locked"] for m in r.json()["meals"])


def test_lock_validates_the_body_and_the_version() -> None:
    e = make_edit(link=False)
    client = client_for(e)
    assert client.patch(path(e, 2), json={}).status_code == 422
    assert client.patch(path(e, 2), json={"locked": True, "servings": 3}).status_code == 422
    stale = client.patch(
        path(e, 2), json={"locked": True, "expected_updated_at": "2020-01-01T00:00:00Z"}
    )
    assert error(stale) == (409, "plan_stale") and not e.meal(2).locked


# --- alternatives ---


def test_alternatives_return_up_to_three_with_cost_and_dependents() -> None:
    e = make_edit()
    r = client_for(e).get(path(e, 0, "/alternatives"))
    assert r.status_code == 200
    body = r.json()
    assert body["meal_id"] == str(e.meal(0).id)
    assert body["plan_updated_at"] == r.json()["plan_updated_at"]
    assert 1 <= len(body["alternatives"]) <= 3
    for alt in body["alternatives"]:
        assert alt["title"] and alt["recipe_id"] != str(LIB[0].id)
        assert alt["total_est_cents"] - alt["cost_delta_cents"] == 1300
        assert alt["dependent"]["day"] == 1 and alt["dependent"]["title"]
    # Asking changed nothing.
    assert e.row().updated_at == NOW and e.recipe_ids() == [r.id for r in LIB[:7]]


def test_alternatives_can_be_empty() -> None:
    e = make_edit(link=False, library=make_library(n=7))
    r = client_for(e).get(path(e, 2, "/alternatives"))
    assert r.status_code == 200 and r.json()["alternatives"] == []


# --- swap ---


def test_swap_applies_and_returns_the_updated_plan() -> None:
    e = make_edit(link=False)
    client = client_for(e)
    before = client.get(f"/v1/plans/{e.plan_id}").json()
    r = client.post(path(e, 3, "/swap"), json={"recipe_id": str(LIB[7].id)})
    assert r.status_code == 200
    body = r.json()
    assert (
        body["meals"][3]["recipe_id"] == str(LIB[7].id) and body["meals"][3]["title"] == "Dinner 7"
    )
    assert body["notes_source"] == "template" and body["explanation"] != before["explanation"]
    assert body["updated_at"] != before["updated_at"] and body["regeneration"] is None
    assert [m["id"] for m in body["meals"]] == [m["id"] for m in before["meals"]]


@pytest.mark.parametrize(
    ("setup", "recipe", "expected"),
    [
        ({"locked": (3,)}, 7, (409, "meal_locked")),
        ({}, 2, (409, "recipe_in_plan")),
        ({}, 99, (404, "recipe_not_found")),
        ({"locked": (1,)}, 9, (409, "locked_dependent")),
    ],
)
def test_swap_errors_have_codes_and_change_nothing(
    setup: dict[str, tuple[int, ...]], recipe: int, expected: tuple[int, str]
) -> None:
    e = make_edit(**setup)
    day = 0 if expected[1] == "locked_dependent" else 3
    target = LIB[recipe].id if recipe < 12 else uuid.uuid4()
    r = client_for(e).post(path(e, day, "/swap"), json={"recipe_id": str(target)})
    assert error(r) == expected and r.json()["error"]["message"]
    assert e.recipe_ids() == [x.id for x in LIB[:7]] and not e.plans.replaced


def test_swap_needs_a_recipe_id_and_a_known_meal() -> None:
    e = make_edit(link=False)
    client = client_for(e)
    assert client.post(path(e, 3, "/swap"), json={}).status_code == 422
    missing = f"/v1/plans/{e.plan_id}/meals/{uuid.uuid4()}/swap"
    assert error(client.post(missing, json={"recipe_id": str(LIB[7].id)})) == (404, "not_found")


# --- ownership ---


def test_another_user_cannot_touch_the_plan_at_all() -> None:
    e = make_edit()
    snapshot = e.row()
    client = client_for(e, OTHER)
    meal = e.meal(3).id
    base = f"/v1/plans/{e.plan_id}"
    responses = [
        client.patch(f"{base}/meals/{meal}", json={"locked": True}),
        client.get(f"{base}/meals/{meal}/alternatives"),
        client.post(f"{base}/meals/{meal}/swap", json={"recipe_id": str(LIB[7].id)}),
        client.post(f"{base}/regenerate"),
    ]
    assert [error(r) for r in responses] == [(404, "not_found")] * 4
    assert e.row() == snapshot and not e.plans.jobs and not e.plans.counts


@pytest.mark.parametrize("status", ["generating", "infeasible", "archived"])
def test_a_plan_that_is_not_ready_is_not_editable(status: str) -> None:
    e = make_edit(status=status)
    client = client_for(e)
    r = client.patch(path(e, 3), json={"locked": True})
    assert error(r) == (409, "plan_not_editable")
    assert error(client.post(f"/v1/plans/{e.plan_id}/regenerate")) == (409, "plan_not_editable")


# --- regenerate ---


def test_regenerate_is_accepted_once_and_shows_as_running() -> None:
    e = make_edit()
    client = client_for(e)
    r = client.post(f"/v1/plans/{e.plan_id}/regenerate")
    assert r.status_code == 202
    accepted = r.json()
    assert accepted["status"] == "regenerating" and accepted["plan_id"] == str(e.plan_id)
    assert client.post(f"/v1/plans/{e.plan_id}/regenerate").json() == accepted  # no second job
    assert len(e.plans.jobs) == 1 and sum(e.plans.counts.values()) == 1

    plan = client.get(f"/v1/plans/{e.plan_id}").json()
    assert plan["status"] == "ready"  # the usable plan is still there while it rebuilds
    assert plan["regeneration"] == {
        "job_id": accepted["job_id"],
        "status": "running",
        "message": None,
    }
    # Editing waits for the rebuild.
    assert error(client.patch(path(e, 3), json={"locked": True})) == (409, "plan_regenerating")


def test_regenerate_counts_toward_the_daily_plan_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "mise.routers.plans.get_settings", lambda: SimpleNamespace(PLAN_GENERATIONS_PER_DAY=1)
    )
    e = make_edit()
    client = client_for(e)
    first = client.post(f"/v1/plans/{e.plan_id}/regenerate")
    assert first.status_code == 202
    e.plans.finish_job(uuid.UUID(first.json()["job_id"]), "succeeded", "applied")
    again = client.post(f"/v1/plans/{e.plan_id}/regenerate")
    assert error(again) == (429, "rate_limited")
    assert len(e.plans.jobs) == 1 and sum(e.plans.counts.values()) == 1


def test_regenerate_with_an_unusable_lock_is_refused_before_it_costs_anything() -> None:
    e = make_edit(locked=(3,), library=make_library(r3={"ingredients": []}))
    # A locked dinner whose recipe was deleted can't be kept.
    del e.recipes.rows[LIB[3].id]
    r = client_for(e).post(f"/v1/plans/{e.plan_id}/regenerate")
    assert (
        error(r) == (409, "locked_meal_ineligible") and "Thursday" in r.json()["error"]["message"]
    )
    assert not e.plans.jobs and not e.plans.counts and e.meal(3).locked


@pytest.mark.parametrize(
    ("job_status", "outcome", "status", "has_message"),
    [
        ("failed", None, "failed", True),
        ("cancelled", None, "failed", True),
        ("succeeded", "infeasible", "infeasible", True),
        ("succeeded", "locked_ineligible", "locked_ineligible", True),
        ("succeeded", "stale", "stale", True),
        ("succeeded", "applied", "applied", False),
    ],
)
def test_a_regeneration_that_did_not_apply_says_so_and_keeps_the_plan(
    job_status: str, outcome: str | None, status: str, has_message: bool
) -> None:
    e = make_edit()
    client = client_for(e)
    before = client.get(f"/v1/plans/{e.plan_id}").json()
    job = uuid.UUID(client.post(f"/v1/plans/{e.plan_id}/regenerate").json()["job_id"])
    e.plans.finish_job(job, job_status, outcome)
    plan = client.get(f"/v1/plans/{e.plan_id}").json()
    assert plan["status"] == "ready" and plan["error"] is None
    assert plan["regeneration"]["status"] == status
    assert bool(plan["regeneration"]["message"]) is has_message
    assert plan["meals"] == before["meals"] and plan["explanation"] == before["explanation"]
    # The next edit clears the notice.
    after = client.patch(path(e, 3), json={"locked": True}).json()
    assert after["regeneration"] is None


def test_the_plan_list_carries_the_regeneration_notice_too() -> None:
    e = make_edit()
    client = client_for(e)
    client.post(f"/v1/plans/{e.plan_id}/regenerate")
    (listed,) = client.get("/v1/plans").json()
    assert listed["regeneration"]["status"] == "running" and "meals" not in listed


def test_the_real_edit_service_prices_from_the_cache_only() -> None:
    from mise.pricing.provider import NoProvider
    from mise.pricing.service import PriceService

    service = get_edit_service(object())  # type: ignore[arg-type]
    quoter = service._d.quoter
    assert isinstance(quoter, PriceService) and isinstance(quoter._provider, NoProvider)
