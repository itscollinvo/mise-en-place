import json
import logging
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
import structlog
from fastapi.testclient import TestClient
from pydantic import ValidationError

from mise.auth import current_user
from mise.db.profiles import get_profile_repo
from mise.log import REDACTED, configure_logging, redact_sensitive
from mise.main import create_app
from mise.schemas.profile import ProfileIn, ProfileOut

USER_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
OTHER_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")

VALID: dict[str, Any] = {
    "display_name": "Sam",
    "household_size": 3,
    "zip": "94110",
    "diet": ["vegetarian"],
    "allergies": ["peanut", "sesame"],
    "dislikes": [str(uuid.uuid4())],
    "cuisine_prefs": {"liked": ["thai", "mexican"], "avoid": ["german"]},
    "weekly_budget_cents": 9500,
    "max_cook_minutes": 45,
    "units": "metric",
}


# --- schema validation ---


def test_valid_profile() -> None:
    p = ProfileIn.model_validate(VALID)
    assert p.weekly_budget_cents == 9500
    assert p.zip == "94110"


def test_defaults() -> None:
    p = ProfileIn.model_validate({})
    assert p.household_size == 2
    assert p.units == "imperial"
    assert p.allergies == []


@pytest.mark.parametrize(
    "patch",
    [
        {"weekly_budget_cents": 0},
        {"weekly_budget_cents": -5},
        {"weekly_budget_cents": 12.5},
        {"zip": "9411"},
        {"zip": "941100"},
        {"zip": "9411a"},
        {"zip": "94110\n"},
        {"diet": ["carnivore"]},
        {"household_size": 13},
        {"household_size": 0},
        {"allergies": ["gluten"]},
        {"dislikes": ["not-a-uuid"]},
        {"cuisine_prefs": {"liked": ["atlantis"]}},
        {"max_cook_minutes": 0},
        {"units": "furlongs"},
    ],
)
def test_invalid_profile(patch: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ProfileIn.model_validate({**VALID, **patch})


def test_lists_are_deduped() -> None:
    p = ProfileIn.model_validate({"allergies": ["egg", "egg", "milk"]})
    assert p.allergies == ["egg", "milk"]


# --- router with an in-memory repo ---


class FakeRepo:
    def __init__(self) -> None:
        self.rows: dict[uuid.UUID, ProfileOut] = {}

    async def get(self, user_id: uuid.UUID) -> ProfileOut | None:
        return self.rows.get(user_id)

    async def upsert(self, user_id: uuid.UUID, data: ProfileIn) -> ProfileOut:
        now = datetime.now(UTC)
        prev = self.rows.get(user_id)
        row = ProfileOut(
            **data.model_dump(),
            id=user_id,
            onboarded_at=prev.onboarded_at if prev else now,
            created_at=prev.created_at if prev else now,
            updated_at=now,
        )
        self.rows[user_id] = row
        return row


@pytest.fixture
def repo() -> FakeRepo:
    return FakeRepo()


@pytest.fixture
def client(repo: FakeRepo) -> Iterator[TestClient]:
    app = create_app()
    app.dependency_overrides[current_user] = lambda: str(USER_ID)
    app.dependency_overrides[get_profile_repo] = lambda: repo
    yield TestClient(app)


def test_get_404_when_missing(client: TestClient) -> None:
    r = client.get("/v1/profile")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_found"


def test_put_then_get(client: TestClient) -> None:
    r = client.put("/v1/profile", json=VALID)
    assert r.status_code == 200
    assert r.json()["id"] == str(USER_ID)
    assert r.json()["weekly_budget_cents"] == 9500
    got = client.get("/v1/profile")
    assert got.status_code == 200
    assert got.json()["allergies"] == ["peanut", "sesame"]


def test_put_uses_token_user_not_body(client: TestClient, repo: FakeRepo) -> None:
    r = client.put("/v1/profile", json={**VALID, "id": str(OTHER_ID), "user_id": str(OTHER_ID)})
    assert r.status_code == 200
    assert r.json()["id"] == str(USER_ID)
    assert list(repo.rows) == [USER_ID]


def test_users_cannot_read_each_others_profiles(client: TestClient, repo: FakeRepo) -> None:
    client.put("/v1/profile", json=VALID)
    client.app.dependency_overrides[current_user] = lambda: str(OTHER_ID)  # type: ignore[attr-defined]
    assert client.get("/v1/profile").status_code == 404


def test_put_validation_error_uses_error_shape_and_does_not_echo_body(client: TestClient) -> None:
    secret = "shellfish-secret-marker"
    r = client.put("/v1/profile", json={**VALID, "allergies": [secret]})
    assert r.status_code == 422
    body = r.json()
    assert body["error"]["code"] == "validation_error"
    assert secret not in r.text


def test_non_uuid_subject_is_unauthorized(client: TestClient) -> None:
    client.app.dependency_overrides[current_user] = lambda: "user-123"  # type: ignore[attr-defined]
    assert client.get("/v1/profile").status_code == 401


# --- logging redaction ---


def test_redaction_covers_profile_fields() -> None:
    event = {
        "event": "profile_saved",
        "allergies": ["peanut"],
        "diet": ["halal"],
        "dislikes": [str(uuid.uuid4())],
        "profile": {"allergies": ["egg"], "diet": ["kosher"], "dislikes": ["x"], "zip": "94110"},
    }
    out = redact_sensitive(None, "info", dict(event))
    assert out["allergies"] == REDACTED
    assert out["diet"] == REDACTED
    assert out["dislikes"] == REDACTED
    assert out["profile"]["allergies"] == REDACTED
    assert out["profile"]["diet"] == REDACTED
    assert out["profile"]["dislikes"] == REDACTED


def test_logger_output_never_contains_allergies(caplog: pytest.LogCaptureFixture) -> None:
    configure_logging(logging.INFO)
    caplog.set_level(logging.INFO)
    structlog.get_logger("t").info("x", allergies=["peanut"], diet=["halal"], dislikes=["abc"])
    err = "\n".join(r.getMessage() for r in caplog.records)
    assert json.loads(err.splitlines()[-1])["allergies"] == REDACTED
    assert "peanut" not in err
    assert "halal" not in err
