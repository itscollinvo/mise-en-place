import logging
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
import structlog
from fastapi.testclient import TestClient

from mise.auth import current_user
from mise.db.ingredients import get_ingredient_matcher
from mise.db.recipes import get_recipe_repo
from mise.log import REDACTED, configure_logging, redact_sensitive
from mise.main import create_app
from mise.recipes.canonicalize import Candidate
from recipe_fakes import FakeMatcher, FakeRecipeRepo

USER = uuid.UUID("11111111-1111-1111-1111-111111111111")
OTHER = uuid.UUID("22222222-2222-2222-2222-222222222222")
ONION = uuid.UUID("00000000-0000-0000-0000-000000000001")
GARLIC = uuid.UUID("00000000-0000-0000-0000-000000000002")
SHALLOT = uuid.UUID("00000000-0000-0000-0000-000000000003")
CATALOG = {ONION: "yellow onion", GARLIC: "garlic", SHALLOT: "shallot"}

BODY: dict[str, Any] = {
    "title": "Weeknight pasta",
    "servings": 4,
    "cuisine": "italian",
    "ingredients": [
        {"raw_text": "Yellow Onions", "qty": 2, "unit": "each"},
        {"raw_text": "garlic", "qty": 3, "unit": "clove", "prep_note": "minced"},
        {"raw_text": "mystery spice", "qty": "0.333"},
    ],
    "steps": [{"text": "Boil water", "timer_seconds": 600}, {"text": "Cook."}],
}


@pytest.fixture
def repo() -> FakeRecipeRepo:
    return FakeRecipeRepo(CATALOG)


@pytest.fixture
def matcher() -> FakeMatcher:
    return FakeMatcher(
        {"yellow onion": ONION, "garlic": GARLIC},
        similar={"shalot": [Candidate(SHALLOT, 0.8), Candidate(ONION, 0.2)]},
    )


@pytest.fixture
def client(repo: FakeRecipeRepo, matcher: FakeMatcher) -> Iterator[TestClient]:
    app = create_app()
    app.dependency_overrides[current_user] = lambda: str(USER)
    app.dependency_overrides[get_recipe_repo] = lambda: repo
    app.dependency_overrides[get_ingredient_matcher] = lambda: matcher
    yield TestClient(app)


def as_user(client: TestClient, user: uuid.UUID) -> None:
    client.app.dependency_overrides[current_user] = lambda: str(user)  # type: ignore[attr-defined]


def create(client: TestClient, **patch: Any) -> dict[str, Any]:
    r = client.post("/v1/recipes", json={**BODY, **patch})
    assert r.status_code == 201, r.text
    return r.json()


# --- create ---


def test_create_canonicalizes_and_reports_match_status(client: TestClient) -> None:
    rec = create(client)
    assert rec["source_type"] == "manual"
    onion, garlic, mystery = rec["ingredients"]
    assert (onion["match_status"], onion["ingredient_id"]) == ("matched", str(ONION))
    assert onion["canonical_name"] == "yellow onion"
    assert garlic["match_status"] == "matched"
    # Unmatched keeps raw_text and has no canonical id.
    assert mystery["match_status"] == "unmatched"
    assert mystery["ingredient_id"] is None
    assert mystery["raw_text"] == "mystery spice"
    assert mystery["qty"] == 0.333
    assert [i["position"] for i in rec["ingredients"]] == [0, 1, 2]
    assert [s["position"] for s in rec["steps"]] == [0, 1]


def test_create_trigram_match(client: TestClient) -> None:
    rec = create(client, ingredients=[{"raw_text": "shalot"}])
    assert rec["ingredients"][0]["canonical_name"] == "shallot"


def test_create_ignores_owner_and_source_in_body(client: TestClient, repo: FakeRecipeRepo) -> None:
    body = {**BODY, "user_id": str(OTHER), "source_type": "ai", "id": str(OTHER)}
    r = client.post("/v1/recipes", json=body)
    assert r.status_code == 201
    owner, rec = repo.rows[uuid.UUID(r.json()["id"])]
    assert owner == USER
    assert rec.source_type == "manual"


def test_create_requires_auth_subject_uuid(client: TestClient) -> None:
    client.app.dependency_overrides[current_user] = lambda: "not-a-uuid"  # type: ignore[attr-defined]
    assert client.post("/v1/recipes", json=BODY).status_code == 401


@pytest.mark.parametrize(
    "patch",
    [
        {"ingredients": []},
        {"steps": []},
        {"title": ""},
        {"title": "   "},
        {"servings": 0},
        {"servings": 25},
        {"ingredients": [{"raw_text": "salt", "qty": -1}]},
        {"ingredients": [{"raw_text": ""}]},
        {"cook_minutes": -1},
    ],
)
def test_create_validation(client: TestClient, patch: dict[str, Any]) -> None:
    r = client.post("/v1/recipes", json={**BODY, **patch})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation_error"


def test_create_without_title_is_422(client: TestClient) -> None:
    body = {k: v for k, v in BODY.items() if k != "title"}
    assert client.post("/v1/recipes", json=body).status_code == 422


# --- get, ownership, scaling ---


def test_get_detail(client: TestClient) -> None:
    rec = create(client)
    r = client.get(f"/v1/recipes/{rec['id']}")
    assert r.status_code == 200
    assert r.json()["title"] == "Weeknight pasta"
    assert len(r.json()["ingredients"]) == 3
    assert r.json()["scaled_from_servings"] is None


def test_get_other_users_recipe_is_404_not_403(client: TestClient) -> None:
    rec = create(client)
    as_user(client, OTHER)
    r = client.get(f"/v1/recipes/{rec['id']}")
    assert r.status_code == 404
    missing = client.get(f"/v1/recipes/{uuid.uuid4()}")
    # Same response for "exists but not yours" and "does not exist".
    assert r.json() == missing.json()


def test_get_scaled_does_not_change_stored_recipe(client: TestClient) -> None:
    rec = create(client)
    r = client.get(f"/v1/recipes/{rec['id']}", params={"servings": 6})
    assert r.status_code == 200
    body = r.json()
    assert body["servings"] == 6
    assert body["scaled_from_servings"] == 4
    assert [i["qty"] for i in body["ingredients"]] == [3.0, 4.5, 0.5]
    stored = client.get(f"/v1/recipes/{rec['id']}").json()
    assert stored["servings"] == 4
    assert [i["qty"] for i in stored["ingredients"]] == [2.0, 3.0, 0.333]


def test_scale_keeps_missing_qty(client: TestClient) -> None:
    rec = create(client, ingredients=[{"raw_text": "salt"}])
    r = client.get(f"/v1/recipes/{rec['id']}", params={"servings": 8})
    assert r.json()["ingredients"][0]["qty"] is None


@pytest.mark.parametrize("servings", ["0", "25", "-1", "abc", "1.5"])
def test_scale_param_validation(client: TestClient, servings: str) -> None:
    rec = create(client)
    assert client.get(f"/v1/recipes/{rec['id']}", params={"servings": servings}).status_code == 422


def test_scale_recipe_without_servings(client: TestClient) -> None:
    rec = create(client, servings=None)
    r = client.get(f"/v1/recipes/{rec['id']}", params={"servings": 2})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "cannot_scale"


def test_scale_other_users_recipe_is_404(client: TestClient) -> None:
    rec = create(client)
    as_user(client, OTHER)
    assert client.get(f"/v1/recipes/{rec['id']}", params={"servings": 2}).status_code == 404


# --- list and pagination ---


def test_list_only_returns_callers_recipes(client: TestClient) -> None:
    create(client, title="mine")
    as_user(client, OTHER)
    create(client, title="theirs")
    r = client.get("/v1/recipes")
    assert [i["title"] for i in r.json()["items"]] == ["theirs"]
    as_user(client, USER)
    assert [i["title"] for i in client.get("/v1/recipes").json()["items"]] == ["mine"]


def test_list_pagination_with_opaque_cursor(client: TestClient) -> None:
    for n in range(5):
        create(client, title=f"r{n}")
    first = client.get("/v1/recipes", params={"limit": 2}).json()
    assert [i["title"] for i in first["items"]] == ["r4", "r3"]
    assert first["next_cursor"]
    second = client.get("/v1/recipes", params={"limit": 2, "cursor": first["next_cursor"]}).json()
    assert [i["title"] for i in second["items"]] == ["r2", "r1"]
    third = client.get("/v1/recipes", params={"limit": 2, "cursor": second["next_cursor"]}).json()
    assert [i["title"] for i in third["items"]] == ["r0"]
    assert third["next_cursor"] is None


def test_list_exact_page_has_no_next_cursor(client: TestClient) -> None:
    for n in range(2):
        create(client, title=f"r{n}")
    assert client.get("/v1/recipes", params={"limit": 2}).json()["next_cursor"] is None


def test_list_default_limit_is_20(client: TestClient) -> None:
    for n in range(21):
        create(client, title=f"r{n}")
    body = client.get("/v1/recipes").json()
    assert len(body["items"]) == 20
    assert body["next_cursor"]


@pytest.mark.parametrize(
    "cursor", ["garbage", "e30", "!!!!", "eyJjIjoiMjAyNi0wMS0wMVQwMDowMDowMCIsImkiOiJ4In0"]
)
def test_list_bad_cursor_is_400(client: TestClient, cursor: str) -> None:
    r = client.get("/v1/recipes", params={"cursor": cursor})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "bad_request"


@pytest.mark.parametrize("limit", ["0", "101", "x"])
def test_list_limit_validation(client: TestClient, limit: str) -> None:
    assert client.get("/v1/recipes", params={"limit": limit}).status_code == 422


def test_list_filters(client: TestClient) -> None:
    create(client, title="Pad Thai", cuisine="thai")
    create(client, title="Carbonara", cuisine="italian")
    titles = lambda **p: [i["title"] for i in client.get("/v1/recipes", params=p).json()["items"]]  # noqa: E731
    assert titles(cuisine="Thai") == ["Pad Thai"]
    assert titles(q="carb") == ["Carbonara"]
    assert titles(source_type="manual") == ["Carbonara", "Pad Thai"]
    assert titles(source_type="ai") == []
    assert client.get("/v1/recipes", params={"source_type": "bogus"}).status_code == 422


# --- patch ---


def test_patch_scalar_fields_only(client: TestClient) -> None:
    rec = create(client)
    r = client.patch(f"/v1/recipes/{rec['id']}", json={"title": "New", "cuisine": None})
    assert r.status_code == 200
    body = r.json()
    assert body["title"] == "New"
    assert body["cuisine"] is None
    assert body["servings"] == 4  # untouched
    assert [i["raw_text"] for i in body["ingredients"]] == [
        i["raw_text"] for i in rec["ingredients"]
    ]


def test_patch_recanonicalizes_only_changed_names(client: TestClient, matcher: FakeMatcher) -> None:
    rec = create(client)
    onion, garlic, mystery = rec["ingredients"]
    matcher.queried.clear()
    matcher.exact["shallot"] = SHALLOT
    r = client.patch(
        f"/v1/recipes/{rec['id']}",
        json={
            "ingredients": [
                {"id": onion["id"], "raw_text": "yellow onions", "qty": 3},  # same name
                {"id": garlic["id"], "raw_text": "shallot", "qty": 1},  # renamed
                {"id": mystery["id"], "raw_text": "mystery spice"},  # unchanged, unmatched
                {"raw_text": "new thing"},
            ]
        },
    )
    assert r.status_code == 200, r.text
    got = r.json()["ingredients"]
    assert [i["match_status"] for i in got] == ["matched", "matched", "unmatched", "unmatched"]
    assert got[0]["ingredient_id"] == str(ONION)
    assert got[1]["canonical_name"] == "shallot"
    assert got[0]["qty"] == 3.0
    # Only the renamed and the new line went to the matcher.
    assert matcher.queried == [["shallot", "new thing"]]


def test_patch_ignores_ingredient_ids_from_other_recipes(client: TestClient) -> None:
    mine = create(client)
    as_user(client, OTHER)
    theirs = create(client, ingredients=[{"raw_text": "garlic"}])
    as_user(client, USER)
    foreign_id = theirs["ingredients"][0]["id"]
    r = client.patch(
        f"/v1/recipes/{mine['id']}",
        json={"ingredients": [{"id": foreign_id, "raw_text": "garlic"}]},
    )
    assert r.status_code == 200
    # Treated as a new line (canonicalized again), not copied from the other recipe.
    assert r.json()["ingredients"][0]["ingredient_id"] == str(GARLIC)


def test_patch_replaces_steps(client: TestClient) -> None:
    rec = create(client)
    r = client.patch(f"/v1/recipes/{rec['id']}", json={"steps": [{"text": "Only step"}]})
    assert [s["text"] for s in r.json()["steps"]] == ["Only step"]


@pytest.mark.parametrize(
    "patch",
    [
        {"title": None},
        {"ingredients": None},
        {"steps": None},
        {"ingredients": []},
        {"steps": []},
        {"servings": 99},
        {"yields_leftovers": None},
        {"ingredients": [{"raw_text": "x", "qty": -2}]},
    ],
)
def test_patch_validation(client: TestClient, patch: dict[str, Any]) -> None:
    rec = create(client)
    assert client.patch(f"/v1/recipes/{rec['id']}", json=patch).status_code == 422


def test_patch_other_users_recipe_is_404_and_unchanged(
    client: TestClient, repo: FakeRecipeRepo
) -> None:
    rec = create(client)
    as_user(client, OTHER)
    r = client.patch(f"/v1/recipes/{rec['id']}", json={"title": "hijacked"})
    assert r.status_code == 404
    assert repo.rows[uuid.UUID(rec["id"])][1].title == "Weeknight pasta"


def test_patch_missing_recipe_is_404(client: TestClient) -> None:
    assert client.patch(f"/v1/recipes/{uuid.uuid4()}", json={"title": "x"}).status_code == 404


# --- delete ---


def test_delete(client: TestClient) -> None:
    rec = create(client)
    assert client.delete(f"/v1/recipes/{rec['id']}").status_code == 204
    assert client.get(f"/v1/recipes/{rec['id']}").status_code == 404
    assert client.delete(f"/v1/recipes/{rec['id']}").status_code == 404


def test_delete_other_users_recipe_is_404_and_kept(
    client: TestClient, repo: FakeRecipeRepo
) -> None:
    rec = create(client)
    as_user(client, OTHER)
    assert client.delete(f"/v1/recipes/{rec['id']}").status_code == 404
    assert uuid.UUID(rec["id"]) in repo.rows


def test_delete_recipe_used_by_a_plan_is_409(client: TestClient, repo: FakeRecipeRepo) -> None:
    rec = create(client)
    repo.in_use.add(uuid.UUID(rec["id"]))
    r = client.delete(f"/v1/recipes/{rec['id']}")
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "conflict"


def test_bad_path_id_is_422(client: TestClient) -> None:
    assert client.get("/v1/recipes/not-a-uuid").status_code == 422


# --- logging ---


def test_recipe_requests_never_log_ingredient_names(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    configure_logging(logging.INFO)
    caplog.set_level(logging.INFO)
    rec = create(client, ingredients=[{"raw_text": "peanut butter-secret-marker"}])
    client.patch(f"/v1/recipes/{rec['id']}", json={"title": "t"})
    client.delete(f"/v1/recipes/{rec['id']}")
    out = "\n".join(r.getMessage() for r in caplog.records)
    assert "recipe_created" in out
    assert "peanut" not in out
    structlog.reset_defaults()


def test_redaction_still_covers_allergy_keys() -> None:
    event = {"event": "x", "allergies": ["peanut"], "recipe": {"allergies": ["egg"], "diet": ["x"]}}
    out = redact_sensitive(None, "info", dict(event))
    assert out["allergies"] == REDACTED
    assert out["recipe"]["allergies"] == REDACTED
    assert out["recipe"]["diet"] == REDACTED
