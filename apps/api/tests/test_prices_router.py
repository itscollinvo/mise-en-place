import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from mise.auth import current_user
from mise.db.prices import EstimateRow, get_price_repo
from mise.main import create_app
from mise.pricing.deps import get_price_provider
from mise.routers.prices import MAX_INGREDIENT_IDS
from price_fakes import OTHER, USER, FakePriceRepo, FakeProvider, ing

A = ing(1)
B = ing(2)
UNKNOWN = uuid.UUID(int=999)


@pytest.fixture
def repo() -> FakePriceRepo:
    r = FakePriceRepo([A, B])
    r.estimates.append(EstimateRow(A.id, "000", "oz", 333, 0.4, None))
    return r


@pytest.fixture
def provider() -> FakeProvider:
    return FakeProvider(cents=250)


@pytest.fixture
def client(repo: FakePriceRepo, provider: FakeProvider) -> Iterator[TestClient]:
    app = create_app()
    app.dependency_overrides[current_user] = lambda: str(USER)
    app.dependency_overrides[get_price_repo] = lambda: repo
    app.dependency_overrides[get_price_provider] = lambda: provider
    yield TestClient(app)


def ids_query(*ids: uuid.UUID) -> str:
    return "&".join(f"ingredient_ids={i}" for i in ids)


def test_get_prices_resolves_seed_then_llm(client: TestClient) -> None:
    r = client.get(f"/v1/prices?zip=94110&{ids_query(A.id, B.id)}")
    assert r.status_code == 200
    body = r.json()
    assert body["zip3"] == "941"
    by_id = {q["ingredient_id"]: q for q in body["quotes"]}
    assert by_id[str(A.id)]["source"] == "seed"
    assert by_id[str(A.id)]["package_price_cents"] == 333
    assert by_id[str(B.id)]["source"] == "llm"
    assert by_id[str(B.id)]["package_size"] == 16.0


@pytest.mark.parametrize("zip_", ["9411", "941100", "9411a", "", "94110%0A"])
def test_get_prices_rejects_bad_zip(client: TestClient, zip_: str) -> None:
    r = client.get(f"/v1/prices?zip={zip_}&{ids_query(A.id)}")
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation_error"


def test_get_prices_requires_ids(client: TestClient) -> None:
    assert client.get("/v1/prices?zip=94110").status_code == 422


def test_get_prices_caps_ids_at_60(client: TestClient) -> None:
    ok = [uuid.uuid4() for _ in range(MAX_INGREDIENT_IDS)]
    # Unknown ids give 404, which proves the cap check passed.
    assert client.get(f"/v1/prices?zip=94110&{ids_query(*ok)}").status_code == 404
    too_many = [*ok, uuid.uuid4()]
    r = client.get(f"/v1/prices?zip=94110&{ids_query(*too_many)}")
    assert r.status_code == 422


def test_get_prices_unknown_ingredient_is_404(client: TestClient) -> None:
    r = client.get(f"/v1/prices?zip=94110&{ids_query(A.id, UNKNOWN)}")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_found"


def test_override_put_then_get_then_delete(client: TestClient, repo: FakePriceRepo) -> None:
    r = client.put(f"/v1/prices/overrides/{A.id}", json={"package_price_cents": 199})
    assert r.status_code == 200
    assert r.json()["package_price_cents"] == 199
    assert (USER, A.id) in repo.overrides

    q = client.get(f"/v1/prices?zip=94110&{ids_query(A.id)}").json()["quotes"][0]
    assert (q["source"], q["package_price_cents"]) == ("user", 199)

    assert client.delete(f"/v1/prices/overrides/{A.id}").status_code == 204
    assert (USER, A.id) not in repo.overrides
    q = client.get(f"/v1/prices?zip=94110&{ids_query(A.id)}").json()["quotes"][0]
    assert q["source"] == "seed"


def test_override_with_custom_package(client: TestClient, repo: FakePriceRepo) -> None:
    body = {
        "package_price_cents": 899,
        "package_size": 5,
        "package_unit": "Pounds",
        "store_label": "Costco",
    }
    r = client.put(f"/v1/prices/overrides/{A.id}", json=body)
    assert r.status_code == 200
    assert r.json()["package_unit"] == "lb"
    assert r.json()["package_size"] == 5.0


@pytest.mark.parametrize(
    "body",
    [
        {"package_price_cents": 0},
        {"package_price_cents": -1},
        {"package_price_cents": 1.5},
        {},
        {"package_price_cents": 100, "package_size": 2},
        {"package_price_cents": 100, "package_unit": "lb"},
        {"package_price_cents": 100, "package_size": 2, "package_unit": "smidgen"},
        {"package_price_cents": 100, "package_size": 0, "package_unit": "lb"},
    ],
)
def test_override_validation(client: TestClient, body: dict[str, object]) -> None:
    assert client.put(f"/v1/prices/overrides/{A.id}", json=body).status_code == 422


def test_override_unknown_ingredient_is_404(client: TestClient) -> None:
    r = client.put(f"/v1/prices/overrides/{UNKNOWN}", json={"package_price_cents": 100})
    assert r.status_code == 404
    assert client.delete(f"/v1/prices/overrides/{UNKNOWN}").status_code == 404


def test_overrides_are_per_user(client: TestClient, repo: FakePriceRepo) -> None:
    client.put(f"/v1/prices/overrides/{A.id}", json={"package_price_cents": 199})
    client.app.dependency_overrides[current_user] = lambda: str(OTHER)  # type: ignore[attr-defined]
    q = client.get(f"/v1/prices?zip=94110&{ids_query(A.id)}").json()["quotes"][0]
    assert q["source"] == "seed"
    # Deleting as the other user leaves the first user's override alone.
    assert client.delete(f"/v1/prices/overrides/{A.id}").status_code == 204
    assert (USER, A.id) in repo.overrides


def test_override_user_comes_from_token_not_body(client: TestClient, repo: FakePriceRepo) -> None:
    client.put(
        f"/v1/prices/overrides/{A.id}",
        json={"package_price_cents": 100, "user_id": str(OTHER)},
    )
    assert list(repo.overrides) == [(USER, A.id)]


def test_non_uuid_subject_is_unauthorized(client: TestClient) -> None:
    client.app.dependency_overrides[current_user] = lambda: "user-123"  # type: ignore[attr-defined]
    assert client.get(f"/v1/prices?zip=94110&{ids_query(A.id)}").status_code == 401
