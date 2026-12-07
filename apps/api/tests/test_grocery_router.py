"""Grocery endpoints on in-memory repos: ownership, check/uncheck, exports, and the share link
(create, read, revoke, expiry, read-only). No database."""

import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta

import pytest
import structlog
from fastapi.testclient import TestClient

from grocery_fakes import NOW, OTHER, USER
from mise.auth import current_user
from mise.db.grocery import PlanMealRef, StoredList
from mise.grocery.service import GroceryService
from mise.grocery.share import SHARE_TTL, is_share_token
from mise.main import create_app
from mise.routers.grocery import get_grocery_service
from test_grocery_service import R1, Rig

ITEM_KEYS = {
    "id",
    "name",
    "qty",
    "unit",
    "needed_qty",
    "est_cost_cents",
    "category",
    "in_pantry",
    "checked",
    "used_by",
}


class Clock:
    def __init__(self) -> None:
        self.now: datetime = NOW

    def __call__(self) -> datetime:
        return self.now


class Env:
    def __init__(self) -> None:
        self.rig = Rig()
        self.rig.seed(chicken=1299, milk=399)
        self.clock = Clock()
        self.service = GroceryService(
            self.rig.grocery,
            self.rig.recipes,
            self.rig.pantry,
            self.rig.profiles,
            self.rig.prices,
            clock=self.clock,
        )
        self.user = USER
        app = create_app()
        app.dependency_overrides[current_user] = lambda: str(self.user)
        app.dependency_overrides[get_grocery_service] = lambda: self.service
        self.client = TestClient(app)
        # The same app with no sign-in at all: what a visitor with a link has.
        public = create_app()
        public.dependency_overrides[get_grocery_service] = lambda: self.service
        self.public = TestClient(public)
        self.anonymous = TestClient(create_app())  # real auth: every owner route is a 401

    def plan(self, owner: uuid.UUID = USER, status: str = "ready") -> uuid.UUID:
        return self.rig.plan(owner, status)

    def stored(self, owner: uuid.UUID, plan_id: uuid.UUID) -> StoredList:
        return self.rig.grocery.lists[owner, plan_id]

    def share(self, plan_id: uuid.UUID) -> str:
        r = self.client.post(f"/v1/plans/{plan_id}/grocery-list/share")
        assert r.status_code in (200, 201), r.text
        token: str = r.json()["token"]
        return token


@pytest.fixture
def env() -> Iterator[Env]:
    yield Env()


def items_by_name(body: dict[str, object]) -> dict[str, dict[str, object]]:
    aisles = body["aisles"]
    assert isinstance(aisles, list)
    return {i["name"]: i for a in aisles for i in a["items"]}


# --- GET list ---


def test_get_builds_the_list_on_first_use_grouped_by_aisle(env: Env) -> None:
    plan_id = env.plan()
    r = env.client.get(f"/v1/plans/{plan_id}/grocery-list")
    assert r.status_code == 200
    body = r.json()
    assert [a["category"] for a in body["aisles"]] == [
        "meat_seafood",
        "dairy_eggs",
        "spices",
    ]
    assert [a["label"] for a in body["aisles"]] == ["Meat & seafood", "Dairy & eggs", "Spices"]
    assert [a["subtotal_cents"] for a in body["aisles"]] == [2598, 399, 0]
    assert body["total_est_cents"] == 2598 + 399 + body["staples_allowance_cents"]
    assert body["plan_id"] == str(plan_id) and body["share"] is None
    chicken = items_by_name(body)["chicken breast"]
    assert set(chicken) == ITEM_KEYS
    assert chicken["checked"] is False and chicken["est_cost_cents"] == 2598
    assert items_by_name(body)["salt"]["in_pantry"] is True

    assert env.rig.grocery.saves == 1
    again = env.client.get(f"/v1/plans/{plan_id}/grocery-list")
    assert again.json() == body
    assert env.rig.grocery.saves == 1  # the saved list is returned, not rebuilt


def test_get_refuses_other_users_missing_and_unready_plans(env: Env) -> None:
    theirs = env.plan(OTHER)
    for plan_id in (theirs, uuid.uuid4()):
        r = env.client.get(f"/v1/plans/{plan_id}/grocery-list")
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    assert env.rig.grocery.saves == 0

    generating = env.plan(USER, "generating")
    r = env.client.get(f"/v1/plans/{generating}/grocery-list")
    assert r.status_code == 409 and r.json()["error"]["code"] == "plan_not_ready"

    empty = env.rig.grocery.add_plan(USER, [])
    assert env.client.get(f"/v1/plans/{empty}/grocery-list").status_code == 409


def test_every_owner_route_needs_a_sign_in(env: Env) -> None:
    plan_id = env.plan()
    item_id = uuid.uuid4()
    calls = [
        ("get", f"/v1/plans/{plan_id}/grocery-list"),
        ("post", f"/v1/plans/{plan_id}/grocery-list/rebuild"),
        ("get", f"/v1/plans/{plan_id}/grocery-list/export"),
        ("post", f"/v1/plans/{plan_id}/grocery-list/share"),
        ("delete", f"/v1/plans/{plan_id}/grocery-list/share"),
        ("patch", f"/v1/grocery-items/{item_id}"),
    ]
    for method, url in calls:
        r = env.anonymous.request(
            method, url, json={"checked": True} if method == "patch" else None
        )
        assert r.status_code == 401, (method, url)


# --- check / uncheck ---


def test_check_and_uncheck_an_item(env: Env) -> None:
    plan_id = env.plan()
    body = env.client.get(f"/v1/plans/{plan_id}/grocery-list").json()
    milk = items_by_name(body)["milk"]
    url = f"/v1/grocery-items/{milk['id']}"

    r = env.client.patch(url, json={"checked": True})
    assert r.status_code == 200
    assert set(r.json()) == ITEM_KEYS
    assert r.json() == {**milk, "checked": True}
    assert items_by_name(env.client.get(f"/v1/plans/{plan_id}/grocery-list").json())["milk"][
        "checked"
    ]
    # Checking again changes nothing.
    assert env.client.patch(url, json={"checked": True}).json()["checked"] is True

    r = env.client.patch(url, json={"checked": False})
    assert r.status_code == 200 and r.json()["checked"] is False
    assert not items_by_name(env.client.get(f"/v1/plans/{plan_id}/grocery-list").json())["milk"][
        "checked"
    ]


def test_another_user_cannot_check_an_item_and_nothing_changes(env: Env) -> None:
    plan_id = env.plan()
    body = env.client.get(f"/v1/plans/{plan_id}/grocery-list").json()
    chicken_id = items_by_name(body)["chicken breast"]["id"]

    env.user = OTHER
    r = env.client.patch(f"/v1/grocery-items/{chicken_id}", json={"checked": True})
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    # Unknown ids look exactly the same.
    r2 = env.client.patch(f"/v1/grocery-items/{uuid.uuid4()}", json={"checked": True})
    assert r2.status_code == 404 and r2.json() == r.json()

    env.user = USER
    after = env.client.get(f"/v1/plans/{plan_id}/grocery-list").json()
    assert items_by_name(after)["chicken breast"]["checked"] is False


@pytest.mark.parametrize(
    "body",
    [{}, {"checked": "maybe"}, {"checked": None}, {"checked": True, "qty": 3}, {"qty": 3}],
)
def test_check_body_is_strict(env: Env, body: dict[str, object]) -> None:
    plan_id = env.plan()
    listed = env.client.get(f"/v1/plans/{plan_id}/grocery-list").json()
    item_id = items_by_name(listed)["milk"]["id"]
    assert env.client.patch(f"/v1/grocery-items/{item_id}", json=body).status_code == 422


def test_checked_items_stay_checked_through_a_rebuild(env: Env) -> None:
    plan_id = env.plan()
    listed = env.client.get(f"/v1/plans/{plan_id}/grocery-list").json()
    item_id = items_by_name(listed)["milk"]["id"]
    env.client.patch(f"/v1/grocery-items/{item_id}", json={"checked": True})
    token = env.share(plan_id)

    r = env.client.post(f"/v1/plans/{plan_id}/grocery-list/rebuild")
    assert r.status_code == 200
    milk = items_by_name(r.json())["milk"]
    assert milk["id"] == item_id and milk["checked"] is True
    assert r.json()["share"]["token"] == token  # the link survives too
    assert env.public.get(f"/v1/share/{token}").status_code == 200


def test_rebuild_is_owner_only(env: Env) -> None:
    theirs = env.plan(OTHER)
    assert env.client.post(f"/v1/plans/{theirs}/grocery-list/rebuild").status_code == 404


# --- export ---


def test_export_text(env: Env) -> None:
    plan_id = env.plan()
    listed = env.client.get(f"/v1/plans/{plan_id}/grocery-list").json()
    env.client.patch(
        f"/v1/grocery-items/{items_by_name(listed)['milk']['id']}", json={"checked": True}
    )
    for url in (
        f"/v1/plans/{plan_id}/grocery-list/export",
        f"/v1/plans/{plan_id}/grocery-list/export?format=text",
    ):
        r = env.client.get(url)
        assert r.status_code == 200
        assert r.headers["content-type"] == "text/plain; charset=utf-8"
        assert r.headers["content-disposition"] == 'attachment; filename="grocery-list.txt"'
        assert r.headers["cache-control"] == "private, no-store"
        assert r.headers["x-content-type-options"] == "nosniff"
    lines = r.text.splitlines()
    assert lines[0] == "Grocery list" and lines[1].startswith("Estimated total: $")
    assert "MEAT & SEAFOOD ($25.98)" in lines
    assert "[ ] chicken breast - 6 lb - $25.98" in lines
    assert "[x] milk - 1 gal - $3.99" in lines


def test_export_csv(env: Env) -> None:
    plan_id = env.plan()
    r = env.client.get(f"/v1/plans/{plan_id}/grocery-list/export?format=csv")
    assert r.status_code == 200
    assert r.headers["content-type"] == "text/csv; charset=utf-8"
    assert r.headers["content-disposition"] == 'attachment; filename="grocery-list.csv"'
    lines = r.text.split("\r\n")
    assert lines[0] == "Aisle,Item,Quantity,Unit,Estimated cost (USD),In pantry,Checked"
    assert "Meat & seafood,chicken breast,6,lb,25.98,no,no" in lines
    assert any(row.startswith("Spices,salt,") and row.endswith(",yes,no") for row in lines)


def test_export_csv_guards_formulas_in_stored_names(env: Env) -> None:
    plan_id = env.plan()
    env.client.get(f"/v1/plans/{plan_id}/grocery-list")  # build
    stored = env.stored(USER, plan_id)
    items = tuple(
        replace(i, display_name='=HYPERLINK("http://evil.example","click")')
        if i.display_name == "milk"
        else i
        for i in stored.items
    )
    env.rig.grocery.lists[USER, plan_id] = replace(stored, items=items)
    body = env.client.get(f"/v1/plans/{plan_id}/grocery-list/export?format=csv").text
    assert '"\'=HYPERLINK(""http://evil.example"",""click"")"' in body
    assert "\n=HYPERLINK" not in body and ",=HYPERLINK" not in body


def test_export_rejects_unknown_formats_and_other_users(env: Env) -> None:
    plan_id = env.plan()
    r = env.client.get(f"/v1/plans/{plan_id}/grocery-list/export?format=pdf")
    assert r.status_code == 422
    env.user = OTHER
    for fmt in ("text", "csv"):
        r = env.client.get(f"/v1/plans/{plan_id}/grocery-list/export?format={fmt}")
        assert r.status_code == 404 and "chicken" not in r.text


# --- sharing ---


def test_create_share_returns_a_token_that_expires_in_seven_days(env: Env) -> None:
    plan_id = env.plan()
    r = env.client.post(f"/v1/plans/{plan_id}/grocery-list/share")
    assert r.status_code == 201
    body = r.json()
    assert set(body) == {"token", "path", "expires_at"}
    assert is_share_token(body["token"]) and body["path"] == f"/share/{body['token']}"
    assert datetime.fromisoformat(body["expires_at"]) == NOW + SHARE_TTL
    assert env.stored(USER, plan_id).share_token == body["token"]

    # Asking again while the link is live gives the same link.
    again = env.client.post(f"/v1/plans/{plan_id}/grocery-list/share")
    assert again.status_code == 200 and again.json() == body
    # The owner's list shows it.
    assert env.client.get(f"/v1/plans/{plan_id}/grocery-list").json()["share"] == body


def test_only_the_owner_can_share_or_revoke(env: Env) -> None:
    plan_id = env.plan()
    token = env.share(plan_id)
    env.user = OTHER
    assert env.client.post(f"/v1/plans/{plan_id}/grocery-list/share").status_code == 404
    assert env.client.delete(f"/v1/plans/{plan_id}/grocery-list/share").status_code == 404
    # The attempt neither revoked the link nor handed out its token.
    assert env.public.get(f"/v1/share/{token}").status_code == 200
    assert token not in env.client.get(f"/v1/plans/{plan_id}/grocery-list").text
    assert env.stored(USER, plan_id).share_token == token


def test_a_missing_plan_cannot_be_shared(env: Env) -> None:
    ghost = uuid.uuid4()
    assert env.client.post(f"/v1/plans/{ghost}/grocery-list/share").status_code == 404
    assert env.client.delete(f"/v1/plans/{ghost}/grocery-list/share").status_code == 404
    unready = env.plan(USER, "generating")
    assert env.client.post(f"/v1/plans/{unready}/grocery-list/share").status_code == 409


def test_the_public_list_needs_no_sign_in_and_shows_no_private_data(env: Env) -> None:
    plan_id = env.plan()
    listed = env.client.get(f"/v1/plans/{plan_id}/grocery-list").json()
    env.client.patch(
        f"/v1/grocery-items/{items_by_name(listed)['milk']['id']}", json={"checked": True}
    )
    token = env.share(plan_id)

    r = env.public.get(f"/v1/share/{token}")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"total_est_cents", "expires_at", "aisles"}
    assert body["total_est_cents"] == listed["total_est_cents"]
    names = {i["name"] for a in body["aisles"] for i in a["items"]}
    assert names == {"chicken breast", "milk"}  # the staple in the pantry is not listed
    for aisle in body["aisles"]:
        assert set(aisle) == {"category", "label", "subtotal_cents", "items"}
        for it in aisle["items"]:
            assert set(it) == {"name", "qty", "unit", "est_cost_cents"}
    # Nothing that identifies the owner, the plan, the rows or the dinners.
    stored = env.stored(USER, plan_id)
    private = {str(USER), str(stored.id), str(plan_id)}
    private |= {str(i.id) for i in stored.items} | {str(m) for i in stored.items for m in i.used_by}
    assert not any(p in r.text for p in private)
    assert "checked" not in r.text and "user" not in r.text
    # Not cacheable, not indexable, no referrer.
    assert r.headers["cache-control"] == "private, no-store"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert r.headers["x-robots-tag"] == "noindex, nofollow"
    assert datetime.fromisoformat(body["expires_at"]) == NOW + SHARE_TTL


def test_the_public_endpoint_is_read_only(env: Env) -> None:
    plan_id = env.plan()
    listed = env.client.get(f"/v1/plans/{plan_id}/grocery-list").json()
    milk_id = items_by_name(listed)["milk"]["id"]
    token = env.share(plan_id)
    before = env.stored(USER, plan_id)

    url = f"/v1/share/{token}"
    for method in ("post", "put", "patch", "delete"):
        r = env.public.request(method, url, json={"checked": True})
        assert r.status_code == 405, method
    # Holding the token does not authenticate the holder anywhere else.
    for client in (env.anonymous,):
        assert (
            client.patch(f"/v1/grocery-items/{milk_id}", json={"checked": True}).status_code == 401
        )
        assert client.post(f"/v1/plans/{plan_id}/grocery-list/share").status_code == 401
        assert client.delete(f"/v1/plans/{plan_id}/grocery-list/share").status_code == 401
        assert client.get(f"/v1/plans/{plan_id}/grocery-list").status_code == 401
        r = client.get(
            f"/v1/plans/{plan_id}/grocery-list", headers={"Authorization": f"Bearer {token}"}
        )
        assert r.status_code == 401
    # There is no item or export route under /share.
    assert env.public.patch(f"{url}/items/{milk_id}", json={"checked": True}).status_code == 404
    assert env.public.get(f"{url}/export").status_code == 404
    assert env.stored(USER, plan_id) == before


def test_revoking_stops_access_at_once(env: Env) -> None:
    plan_id = env.plan()
    token = env.share(plan_id)
    assert env.public.get(f"/v1/share/{token}").status_code == 200

    assert env.client.delete(f"/v1/plans/{plan_id}/grocery-list/share").status_code == 204
    r = env.public.get(f"/v1/share/{token}")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    assert env.client.get(f"/v1/plans/{plan_id}/grocery-list").json()["share"] is None
    # Revoking again is fine; sharing again makes a different link and the old one stays dead.
    assert env.client.delete(f"/v1/plans/{plan_id}/grocery-list/share").status_code == 204
    fresh = env.share(plan_id)
    assert fresh != token
    assert env.public.get(f"/v1/share/{token}").status_code == 404
    assert env.public.get(f"/v1/share/{fresh}").status_code == 200


def test_expired_unknown_and_malformed_tokens_all_look_the_same(env: Env) -> None:
    plan_id = env.plan()
    token = env.share(plan_id)
    revoked_plan = env.plan()
    revoked = env.share(revoked_plan)
    env.client.delete(f"/v1/plans/{revoked_plan}/grocery-list/share")

    env.clock.now = NOW + SHARE_TTL - timedelta(seconds=1)
    assert env.public.get(f"/v1/share/{token}").status_code == 200
    env.clock.now = NOW + SHARE_TTL
    expired = env.public.get(f"/v1/share/{token}")

    unknown = env.public.get("/v1/share/" + "A" * 43)
    malformed = env.public.get("/v1/share/not-a-token")
    gone = env.public.get(f"/v1/share/{revoked}")
    assert [r.status_code for r in (expired, unknown, malformed, gone)] == [404] * 4
    assert expired.json() == unknown.json() == malformed.json() == gone.json()
    assert token not in expired.text

    # The owner sees no live link and can make a new one.
    assert env.client.get(f"/v1/plans/{plan_id}/grocery-list").json()["share"] is None
    r = env.client.post(f"/v1/plans/{plan_id}/grocery-list/share")
    assert r.status_code == 201 and r.json()["token"] != token
    assert env.public.get(f"/v1/share/{token}").status_code == 404
    assert env.public.get(f"/v1/share/{r.json()['token']}").status_code == 200


def test_tokens_are_distinct_per_list_and_a_token_shows_only_its_own_list(env: Env) -> None:
    mine = env.plan()
    other_meals = [PlanMealRef(uuid.UUID(int=8000), 0, R1.id, 2)]
    theirs = env.rig.grocery.add_plan(OTHER, other_meals)
    t_mine = env.share(mine)
    env.user = OTHER
    t_theirs = env.share(theirs)
    assert t_mine != t_theirs
    mine_total = env.stored(USER, mine).total_est_cents
    their_total = env.stored(OTHER, theirs).total_est_cents
    assert mine_total != their_total  # different weeks of dinners
    assert env.public.get(f"/v1/share/{t_mine}").json()["total_est_cents"] == mine_total
    assert env.public.get(f"/v1/share/{t_theirs}").json()["total_est_cents"] == their_total
    # Revoking one leaves the other alone.
    env.user = USER
    env.client.delete(f"/v1/plans/{mine}/grocery-list/share")
    assert env.public.get(f"/v1/share/{t_mine}").status_code == 404
    assert env.public.get(f"/v1/share/{t_theirs}").status_code == 200


def test_a_hand_written_token_in_the_table_is_never_served(env: Env) -> None:
    plan_id = env.plan()
    env.client.get(f"/v1/plans/{plan_id}/grocery-list")
    stored = env.stored(USER, plan_id)
    env.rig.grocery.lists[USER, plan_id] = replace(
        stored, share_token="guessable", share_expires_at=NOW + SHARE_TTL
    )
    assert env.public.get("/v1/share/guessable").status_code == 404


def test_tokens_are_never_logged(env: Env) -> None:
    plan_id = env.plan()
    with structlog.testing.capture_logs() as logs:
        token = env.share(plan_id)
        env.share(plan_id)
        env.public.get(f"/v1/share/{token}")
        env.public.get("/v1/share/" + "B" * 43)
        env.client.delete(f"/v1/plans/{plan_id}/grocery-list/share")
        env.public.get(f"/v1/share/{token}")
    assert logs  # something was logged...
    assert token not in repr(logs)  # ...but never a token
    assert {e["event"] for e in logs} >= {"grocery_share_created", "grocery_share_revoked"}
