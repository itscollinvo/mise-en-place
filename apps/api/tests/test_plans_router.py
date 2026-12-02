"""Plan endpoints with a fake plan repo and a fake profile repo. No database."""

import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from httpx import Response

from mise.auth import current_user
from mise.db.plans import get_plan_repo
from mise.db.profiles import get_profile_repo
from mise.main import create_app
from mise.schemas.plans import week_start_error
from mise.schemas.profile import ProfileIn
from plan_fakes import FakePlanRepo, FakeProfileRepo, meal_row, plan_row

USER = uuid.UUID("11111111-1111-1111-1111-111111111111")
OTHER = uuid.UUID("22222222-2222-2222-2222-222222222222")


def monday(offset_weeks: int = 0) -> date:
    today = datetime.now(UTC).date()
    return today - timedelta(days=today.weekday()) + timedelta(weeks=offset_weeks)


def make_client(
    repo: FakePlanRepo, profile: ProfileIn | None, *, raise_server_exceptions: bool = True
) -> TestClient:
    app = create_app()
    profiles = FakeProfileRepo(profile)
    app.dependency_overrides[current_user] = lambda: str(USER)
    app.dependency_overrides[get_plan_repo] = lambda: repo
    app.dependency_overrides[get_profile_repo] = lambda: profiles
    return TestClient(app, raise_server_exceptions=raise_server_exceptions)


@pytest.fixture
def repo() -> FakePlanRepo:
    return FakePlanRepo()


@pytest.fixture
def client(repo: FakePlanRepo) -> Iterator[TestClient]:
    yield make_client(repo, ProfileIn(weekly_budget_cents=12000))


def post(client: TestClient, **body: object) -> Response:
    return client.post("/v1/plans", json={"week_start": monday().isoformat(), **body})


# --- week_start rules ---


def test_week_start_rules() -> None:
    today = date(2026, 12, 2)  # a Wednesday
    assert week_start_error(date(2026, 11, 30), today) is None  # this week's Monday
    assert week_start_error(date(2026, 11, 23), today) is None  # last week
    assert week_start_error(date(2027, 1, 25), today) is None  # eight weeks ahead
    assert week_start_error(date(2026, 12, 1), today) is not None  # Tuesday
    assert week_start_error(date(2026, 11, 16), today) is not None  # two weeks back
    assert week_start_error(date(2027, 2, 1), today) is not None  # nine weeks ahead


# --- POST /v1/plans ---


def test_create_returns_202_and_a_generating_plan(client: TestClient, repo: FakePlanRepo) -> None:
    r = post(client)
    assert r.status_code == 202
    body = r.json()
    assert body["status"] == "generating"
    plan_id = uuid.UUID(body["plan_id"])
    assert uuid.UUID(body["job_id"])
    owner, row = repo.plans[plan_id]
    assert owner == USER and row.budget_cents == 12000 and row.week_start == monday()

    got = client.get(f"/v1/plans/{plan_id}").json()
    assert got["status"] == "generating"
    assert got["meals"] == [] and got["error_code"] is None


def test_week_start_must_be_a_monday(client: TestClient, repo: FakePlanRepo) -> None:
    r = client.post("/v1/plans", json={"week_start": (monday() + timedelta(days=1)).isoformat()})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "invalid_week_start"
    assert not repo.plans


@pytest.mark.parametrize("offset", [-2, 9])
def test_week_start_outside_the_window_is_rejected(client: TestClient, offset: int) -> None:
    r = client.post("/v1/plans", json={"week_start": monday(offset).isoformat()})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "invalid_week_start"


def test_unknown_body_fields_are_rejected(client: TestClient) -> None:
    assert post(client, locked=[1]).status_code == 422
    assert post(client, budget_cents=0).status_code == 422


def test_missing_profile_is_404(repo: FakePlanRepo) -> None:
    r = make_client(repo, None).post("/v1/plans", json={"week_start": monday().isoformat()})
    assert r.status_code == 404


def test_no_budget_anywhere_is_409(repo: FakePlanRepo) -> None:
    client = make_client(repo, ProfileIn())
    r = client.post("/v1/plans", json={"week_start": monday().isoformat()})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "profile_incomplete"
    # A budget in the body is enough.
    r = client.post("/v1/plans", json={"week_start": monday().isoformat(), "budget_cents": 9000})
    assert r.status_code == 202


def test_body_budget_overrides_the_profile(client: TestClient, repo: FakePlanRepo) -> None:
    r = post(client, budget_cents=7500)
    _, row = repo.plans[uuid.UUID(r.json()["plan_id"])]
    assert row.budget_cents == 7500


def test_daily_limit_returns_429(
    client: TestClient, repo: FakePlanRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "mise.routers.plans.get_settings", lambda: SimpleNamespace(PLAN_GENERATIONS_PER_DAY=1)
    )
    assert post(client).status_code == 202
    other_week = client.post("/v1/plans", json={"week_start": monday(1).isoformat()})
    assert other_week.status_code == 429
    assert other_week.json()["error"]["code"] == "rate_limited"
    assert len(repo.plans) == 1


def test_a_failed_create_gives_the_count_back(repo: FakePlanRepo) -> None:
    repo.fail_create = RuntimeError("db down")
    client = make_client(repo, ProfileIn(weekly_budget_cents=12000), raise_server_exceptions=False)
    r = client.post("/v1/plans", json={"week_start": monday().isoformat()})
    assert r.status_code == 500
    assert sum(repo.counts.values()) == 0


def test_a_plan_still_generating_is_returned_without_using_the_limit(
    client: TestClient, repo: FakePlanRepo
) -> None:
    first = post(client).json()
    second = post(client)
    assert second.status_code == 202
    assert second.json() == first
    assert sum(repo.counts.values()) == 1
    assert len(repo.plans) == 1
    # A different budget does not start a second job: the plan in flight is returned.
    assert post(client, budget_cents=5000).json() == first
    assert next(iter(repo.plans.values()))[1].budget_cents == 12000


def test_a_failed_plan_does_not_block_a_new_one(client: TestClient, repo: FakePlanRepo) -> None:
    repo.add(USER, week_start=monday(), job_id=uuid.uuid4(), job_status="failed")
    r = post(client)
    assert r.status_code == 202
    assert len(repo.plans) == 2


# --- GET /v1/plans/{id} ---


def test_get_returns_the_plan_with_meals(client: TestClient, repo: FakePlanRepo) -> None:
    producer = meal_row(0, title="Roast chicken")
    leftover = meal_row(
        1,
        title="Chicken tacos",
        is_leftover_of=producer.id,
        leftover_from_day=0,
        transformation_note="Shred it.",
    )
    row = repo.add(
        USER,
        status="ready",
        total_est_cents=9640,
        solver="cpsat",
        explanation="Good week.",
        notes_source="template",
        variety_score=9.0,
        relaxed_constraints=["texture_minimum"],
        meals=(producer, leftover),
    )
    body = client.get(f"/v1/plans/{row.id}").json()
    assert body["status"] == "ready" and body["total_est_cents"] == 9640
    assert body["notes_source"] == "template" and body["relaxed_constraints"] == ["texture_minimum"]
    assert [m["day"] for m in body["meals"]] == [0, 1]
    assert body["meals"][1]["is_leftover_of"] == str(producer.id)
    assert body["meals"][1]["leftover_from_day"] == 0
    assert body["meals"][1]["transformation_note"] == "Shred it."
    assert body["error"] is None


def test_infeasible_plan_carries_its_diagnosis(client: TestClient, repo: FakePlanRepo) -> None:
    row = repo.add(
        USER,
        status="infeasible",
        infeasible_reason="over_budget",
        min_feasible_budget_cents=14500,
        explanation="The cheapest plan that meets your rules is $145.00.",
    )
    body = client.get(f"/v1/plans/{row.id}").json()
    assert body["status"] == "infeasible" and body["meals"] == []
    assert body["infeasible_reason"] == "over_budget"
    assert body["min_feasible_budget_cents"] == 14500


def test_another_users_plan_is_404(repo: FakePlanRepo) -> None:
    row = repo.add(OTHER, status="ready")
    client = make_client(repo, ProfileIn(weekly_budget_cents=12000))
    assert client.get(f"/v1/plans/{row.id}").status_code == 404
    assert client.get(f"/v1/plans/{uuid.uuid4()}").status_code == 404


@pytest.mark.parametrize("job_status", ["failed", "cancelled"])
def test_generating_plan_with_a_dead_job_reads_as_failed(
    client: TestClient, repo: FakePlanRepo, job_status: str
) -> None:
    row = repo.add(USER, job_id=uuid.uuid4(), job_status=job_status)
    body = client.get(f"/v1/plans/{row.id}").json()
    assert body["status"] == "failed"
    assert body["error_code"] == "PLAN_FAILED"
    assert body["error"] == "We couldn't build this plan. Try again."


def test_generating_plan_without_a_job_reads_as_failed(
    client: TestClient, repo: FakePlanRepo
) -> None:
    row = repo.add(USER, job_id=None, job_status=None)
    assert client.get(f"/v1/plans/{row.id}").json()["status"] == "failed"


@pytest.mark.parametrize("job_status", ["queued", "running"])
def test_generating_plan_with_a_live_job_is_generating(
    client: TestClient, repo: FakePlanRepo, job_status: str
) -> None:
    row = repo.add(USER, job_id=uuid.uuid4(), job_status=job_status)
    assert client.get(f"/v1/plans/{row.id}").json()["status"] == "generating"


def test_a_finished_plan_ignores_a_failed_job(client: TestClient, repo: FakePlanRepo) -> None:
    row = repo.add(USER, status="ready", job_id=uuid.uuid4(), job_status="failed")
    assert client.get(f"/v1/plans/{row.id}").json()["status"] == "ready"


# --- GET /v1/plans ---


def test_list_by_week(client: TestClient, repo: FakePlanRepo) -> None:
    this_week = repo.add(
        USER, status="ready", week_start=monday(), created_at=plan_row().created_at
    )
    repo.add(USER, status="ready", week_start=monday(1))
    repo.add(USER, status="archived", week_start=monday())
    repo.add(OTHER, status="ready", week_start=monday())
    listed = client.get("/v1/plans", params={"week_start": monday().isoformat()}).json()
    assert [p["id"] for p in listed] == [str(this_week.id)]
    assert "meals" not in listed[0]
    everything = client.get("/v1/plans").json()
    assert len(everything) == 2
