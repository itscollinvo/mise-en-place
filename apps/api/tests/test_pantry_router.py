import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
import structlog
from fastapi.testclient import TestClient
from pydantic import ValidationError

from mise.auth import current_user
from mise.db.pantry import get_pantry_repo
from mise.log import configure_logging
from mise.main import create_app
from mise.schemas.pantry import PantryItemIn, PantryItemPatch
from pantry_fakes import FakePantryRepo

USER = uuid.UUID("11111111-1111-1111-1111-111111111111")
OTHER = uuid.UUID("22222222-2222-2222-2222-222222222222")
SALT = uuid.UUID("00000000-0000-0000-0000-000000000001")
RICE = uuid.UUID("00000000-0000-0000-0000-000000000002")
OIL = uuid.UUID("00000000-0000-0000-0000-000000000003")
MISSING = uuid.UUID("00000000-0000-0000-0000-0000000000ff")
CATALOG = {SALT: ("salt", True), RICE: ("rice", False), OIL: ("olive oil", True)}


@pytest.fixture
def repo() -> FakePantryRepo:
    return FakePantryRepo(CATALOG)


@pytest.fixture
def client(repo: FakePantryRepo) -> Iterator[TestClient]:
    app = create_app()
    app.dependency_overrides[current_user] = lambda: str(USER)
    app.dependency_overrides[get_pantry_repo] = lambda: repo
    yield TestClient(app)


def as_user(client: TestClient, user: uuid.UUID) -> None:
    client.app.dependency_overrides[current_user] = lambda: str(user)  # type: ignore[attr-defined]


def add(client: TestClient, ingredient: uuid.UUID, **extra: Any) -> dict[str, Any]:
    r = client.post("/v1/pantry", json={"ingredient_id": str(ingredient), **extra})
    assert r.status_code == 201, r.text
    return r.json()


# --- schema validation ---


@pytest.mark.parametrize(
    "extra",
    [
        {"quantity": -1},
        {"quantity": "1.2345"},
        {"quantity": 0.0005},
        {"quantity": 10_000_000},
        {"unit": "x" * 33},
        {"unit": ""},
        {"is_staple": True},  # not a pantry column
        {"user_id": str(OTHER)},
    ],
)
def test_add_rejects_invalid_body(client: TestClient, extra: dict[str, Any]) -> None:
    r = client.post("/v1/pantry", json={"ingredient_id": str(SALT), **extra})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation_error"


def test_schema_quantity_rules() -> None:
    item = PantryItemIn(ingredient_id=SALT, quantity=Decimal("1.250"), unit=" cup ")
    assert item.quantity == Decimal("1.250")
    assert item.unit == "cup"
    assert PantryItemIn(ingredient_id=SALT, quantity=Decimal("0")).quantity == 0
    with pytest.raises(ValidationError):
        PantryItemIn(ingredient_id=SALT, quantity=Decimal("-0.001"))
    with pytest.raises(ValidationError):
        PantryItemIn(ingredient_id=SALT, quantity=Decimal("0.0001"))
    with pytest.raises(ValidationError):
        PantryItemPatch()


def test_add_unit_free_text_at_max(client: TestClient) -> None:
    assert add(client, SALT, unit="y" * 32)["unit"] == "y" * 32


# --- add ---


def test_add_returns_item_and_defaults(client: TestClient) -> None:
    item = add(client, SALT)
    assert item["ingredient_id"] == str(SALT)
    assert item["name"] == "salt"
    assert item["is_staple"] is True
    assert item["quantity"] is None  # "have some"
    assert item["unit"] is None


def test_add_with_quantity_and_unit(client: TestClient) -> None:
    item = add(client, RICE, quantity=2.5, unit="lb")
    assert (item["quantity"], item["unit"]) == (2.5, "lb")


def test_add_unknown_ingredient_is_404(client: TestClient) -> None:
    r = client.post("/v1/pantry", json={"ingredient_id": str(MISSING)})
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_found"


def test_add_duplicate_is_409(client: TestClient, repo: FakePantryRepo) -> None:
    add(client, SALT)
    r = client.post("/v1/pantry", json={"ingredient_id": str(SALT), "quantity": 3})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "conflict"
    assert len(repo.rows) == 1


def test_same_ingredient_allowed_for_different_users(client: TestClient) -> None:
    add(client, SALT)
    as_user(client, OTHER)
    add(client, SALT)


def test_add_ignores_owner_in_body_rejected(client: TestClient, repo: FakePantryRepo) -> None:
    item = add(client, SALT)
    assert repo.rows[uuid.UUID(item["id"])][0] == USER


def test_requires_auth_subject_uuid(client: TestClient) -> None:
    client.app.dependency_overrides[current_user] = lambda: "not-a-uuid"  # type: ignore[attr-defined]
    assert client.get("/v1/pantry").status_code == 401


# --- list ---


def test_list_sorted_by_name_and_scoped_to_caller(client: TestClient) -> None:
    add(client, SALT)
    add(client, RICE)
    add(client, OIL)
    as_user(client, OTHER)
    add(client, SALT)
    as_user(client, USER)
    body = client.get("/v1/pantry").json()
    assert [i["name"] for i in body["items"]] == ["olive oil", "rice", "salt"]
    assert body["next_cursor"] is None


def test_list_empty(client: TestClient) -> None:
    assert client.get("/v1/pantry").json() == {"items": [], "next_cursor": None}


def test_list_pagination_cursor(client: TestClient) -> None:
    for ing in (SALT, RICE, OIL):
        add(client, ing)
    first = client.get("/v1/pantry", params={"limit": 2}).json()
    assert [i["name"] for i in first["items"]] == ["olive oil", "rice"]
    assert first["next_cursor"]
    second = client.get("/v1/pantry", params={"limit": 2, "cursor": first["next_cursor"]}).json()
    assert [i["name"] for i in second["items"]] == ["salt"]
    assert second["next_cursor"] is None


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 201}])
def test_list_limit_bounds(client: TestClient, params: dict[str, int]) -> None:
    assert client.get("/v1/pantry", params=params).status_code == 422


def test_list_bad_cursor_is_400(client: TestClient) -> None:
    assert client.get("/v1/pantry", params={"cursor": "!!!"}).status_code == 400


# --- patch ---


def test_patch_changes_only_sent_fields(client: TestClient) -> None:
    item = add(client, RICE, quantity=2, unit="lb")
    r = client.patch(f"/v1/pantry/{item['id']}", json={"quantity": 1.5})
    assert r.status_code == 200
    assert (r.json()["quantity"], r.json()["unit"]) == (1.5, "lb")


def test_patch_null_clears(client: TestClient) -> None:
    item = add(client, RICE, quantity=2, unit="lb")
    body = client.patch(f"/v1/pantry/{item['id']}", json={"quantity": None, "unit": None}).json()
    assert (body["quantity"], body["unit"]) == (None, None)


def test_patch_empty_body_is_422(client: TestClient) -> None:
    item = add(client, RICE, quantity=2)
    r = client.patch(f"/v1/pantry/{item['id']}", json={})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation_error"


@pytest.mark.parametrize(
    "body", [{"quantity": -1}, {"quantity": "0.1234"}, {"unit": "z" * 33}, {"is_staple": False}]
)
def test_patch_validation(client: TestClient, body: dict[str, Any]) -> None:
    item = add(client, RICE)
    assert client.patch(f"/v1/pantry/{item['id']}", json=body).status_code == 422


# --- ownership ---


def test_other_users_item_is_404_same_as_missing(client: TestClient, repo: FakePantryRepo) -> None:
    item = add(client, SALT, quantity=1)
    as_user(client, OTHER)
    missing = str(uuid.uuid4())
    for method, kwargs in (("patch", {"json": {"quantity": 9}}), ("delete", {})):
        theirs = client.request(method, f"/v1/pantry/{item['id']}", **kwargs)
        gone = client.request(method, f"/v1/pantry/{missing}", **kwargs)
        assert theirs.status_code == gone.status_code == 404
        assert theirs.json() == gone.json()
    # Untouched for the owner.
    assert repo.rows[uuid.UUID(item["id"])][1].quantity == Decimal("1")
    as_user(client, USER)
    assert [i["id"] for i in client.get("/v1/pantry").json()["items"]] == [item["id"]]


def test_patch_unknown_id_is_404(client: TestClient) -> None:
    assert client.patch(f"/v1/pantry/{uuid.uuid4()}", json={"unit": "g"}).status_code == 404


# --- delete ---


def test_delete_204_then_404(client: TestClient, repo: FakePantryRepo) -> None:
    item = add(client, SALT)
    r = client.delete(f"/v1/pantry/{item['id']}")
    assert r.status_code == 204
    assert r.content == b""
    assert not repo.rows
    assert client.delete(f"/v1/pantry/{item['id']}").status_code == 404
    # Can be re-added after removal.
    add(client, SALT)


# --- logging ---


def test_logs_counts_ids_never_names(client: TestClient) -> None:
    configure_logging()
    with structlog.testing.capture_logs() as logs:
        item = add(client, SALT, unit="pinch")
        client.patch(f"/v1/pantry/{item['id']}", json={"quantity": 2})
        client.delete(f"/v1/pantry/{item['id']}")
    text = repr(logs)
    assert logs
    assert "salt" not in text.lower()
    assert "pinch" not in text
