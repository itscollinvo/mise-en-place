"""Import endpoints with a fake repo, a fake queue and mocked DNS."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from extraction_samples import RESPONSES
from import_fakes import FakeImportRepo, public_dns
from job_fakes import FakeQueue
from mise.auth import current_user
from mise.config import get_settings
from mise.db.imports import JobRow, get_import_repo, get_job_queue
from mise.errors import ApiError
from mise.extraction.urls import normalize_url
from mise.main import create_app
from mise.routers.imports import get_resolver
from mise.schemas.imports import split_error
from mise.schemas.recipes import RecipePatch

USER = uuid.UUID("11111111-1111-1111-1111-111111111111")
OTHER = uuid.UUID("22222222-2222-2222-2222-222222222222")
TIKTOK = "https://www.tiktok.com/@chef/video/123?is_from_webapp=1"
IMPORT = "/v1/recipes/import"


@pytest.fixture
def repo() -> FakeImportRepo:
    return FakeImportRepo()


@pytest.fixture
def queue() -> FakeQueue:
    return FakeQueue()


@pytest.fixture
def client(repo: FakeImportRepo, queue: FakeQueue) -> Iterator[TestClient]:
    app = create_app()
    app.dependency_overrides[current_user] = lambda: str(USER)
    app.dependency_overrides[get_import_repo] = lambda: repo
    app.dependency_overrides[get_job_queue] = lambda: queue
    app.dependency_overrides[get_resolver] = lambda: public_dns
    yield TestClient(app)


def draft_result() -> dict[str, Any]:
    r = RESPONSES["tiktok"]
    return {
        "tier": 1,
        "platform": "tiktok",
        "source_url": "https://www.tiktok.com/@chef/video/123",
        "author_handle": "chef",
        "draft": {
            **{
                k: r[k]
                for k in (
                    "title",
                    "servings",
                    "cook_minutes",
                    "cuisine",
                    "flavor_tags",
                    "texture_tags",
                    "yields_leftovers",
                    "leftover_servings",
                    "leftover_base_tag",
                    "consumes_leftover_tag",
                    "is_recipe_complete",
                    "missing",
                )
            },  # fmt: skip
            "ingredients": [
                {**i, "ingredient_id": None, "match_status": "unmatched"} for i in r["ingredients"]
            ],
            "steps": r["steps"],
        },
        "extraction_confidence": 0.9,
        "model_used": "qwen2.5-3b-instruct",
        "needs_tier2": False,
        "needs_input": False,
        "cached": False,
    }


def test_import_enqueues_and_returns_202(client: TestClient, queue: FakeQueue) -> None:
    r = client.post(IMPORT, json={"url": TIKTOK})
    assert r.status_code == 202
    body = r.json()
    assert body["status"] == "queued" and body["cached"] is False
    row = queue.rows[uuid.UUID(body["job_id"])]
    assert row.kind == "extract_recipe"
    normalized = normalize_url(TIKTOK)
    assert row.payload == {"url": normalized.url, "url_hash": normalized.url_hash}


@pytest.mark.parametrize("source_url", [None, TIKTOK])
def test_text_import_queues_tier_three(
    client: TestClient, queue: FakeQueue, source_url: str | None
) -> None:
    response = client.post(
        f"{IMPORT}/text", json={"text": "  Recipe text  ", "source_url": source_url}
    )
    assert response.status_code == 202
    body = response.json()
    row = queue.rows[uuid.UUID(body["job_id"])]
    assert body["status"] == "queued" and not body["cached"]
    assert row.kind == "extract_recipe" and row.payload["user_text"] == "Recipe text"
    assert "url_hash" not in row.payload
    assert row.payload.get("url") == (normalize_url(source_url).url if source_url else None)


@pytest.mark.parametrize("pasted", [" ", "\x00", "a" * 6001])
def test_invalid_text_is_rejected_before_enqueue(
    client: TestClient, queue: FakeQueue, pasted: str
) -> None:
    assert client.post(f"{IMPORT}/text", json={"text": pasted}).status_code == 422
    assert not queue.rows


def test_waiting_job_shows_partial_draft_and_structuring_tier(
    client: TestClient, repo: FakeImportRepo
):
    job_id = uuid.uuid4()
    draft = {**draft_result(), "needs_input": True}
    repo.add_job(USER, JobRow(job_id, "needs_input", draft, "NO_TEXT: Paste the recipe text."))
    result = client.get(f"/v1/jobs/{job_id}").json()
    assert result["status"] == "needs_input" and result["needs_input"]
    assert result["draft"]["title"] == draft["draft"]["title"]
    assert result["error_code"] == "NO_TEXT"
    repo.add_job(USER, JobRow(job_id, "running", draft, None, text_submitted=True))
    result = client.get(f"/v1/jobs/{job_id}").json()
    assert result["status"] == "structuring" and result["tier"] == 3


def test_job_mutation_routes_forward_owner_and_validated_input(client: TestClient):
    job_id, recipe_id = uuid.uuid4(), uuid.uuid4()

    class Mutations:
        calls: list[tuple[str, Any]] = []

        def check_job(self, owner: uuid.UUID, requested_id: uuid.UUID) -> None:
            assert owner == USER
            if requested_id != job_id:
                raise ApiError(404, "not_found", "Job not found")

        async def submit_text(
            self, owner: uuid.UUID, requested_id: uuid.UUID, pasted: str
        ) -> JobRow:
            self.check_job(owner, requested_id)
            self.calls.append(("text", pasted))
            return JobRow(job_id, "queued", None, None, text_submitted=True)

        async def confirm(
            self, owner: uuid.UUID, requested_id: uuid.UUID, edits: RecipePatch | None
        ) -> uuid.UUID:
            self.check_job(owner, requested_id)
            self.calls.append(("confirm", edits.title if edits else None))
            return recipe_id

        async def cancel(self, owner: uuid.UUID, requested_id: uuid.UUID) -> None:
            self.check_job(owner, requested_id)
            self.calls.append(("cancel", None))

    repo = Mutations()
    client.app.dependency_overrides[get_import_repo] = lambda: repo  # type: ignore[attr-defined]
    response = client.post(f"/v1/jobs/{job_id}/text", json={"text": "  Some recipe  "})
    assert response.status_code == 202 and response.json()["tier"] == 3
    assert client.post(f"/v1/jobs/{job_id}/confirm").json() == {"recipe_id": str(recipe_id)}
    response = client.post(f"/v1/jobs/{job_id}/confirm", json={"draft": {"title": "Edited"}})
    assert response.json() == {"recipe_id": str(recipe_id)}
    assert client.delete(f"/v1/jobs/{job_id}").status_code == 204
    assert client.post(f"/v1/jobs/{uuid.uuid4()}/confirm").status_code == 404
    assert repo.calls == [
        ("text", "Some recipe"),
        ("confirm", None),
        ("confirm", "Edited"),
        ("cancel", None),
    ]


def test_cache_hit_returns_200_with_a_readable_job(
    client: TestClient, repo: FakeImportRepo, queue: FakeQueue
) -> None:
    repo.cache[normalize_url(TIKTOK).url_hash] = draft_result()
    r = client.post(IMPORT, json={"url": TIKTOK})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "succeeded" and body["cached"] is True
    assert queue.rows == {}  # nothing enqueued: zero model cost
    assert repo.counts == {}  # a cache hit does not use the daily allowance
    job = client.get(f"/v1/jobs/{body['job_id']}").json()
    assert job["status"] == "succeeded" and job["cached"] is True
    assert job["model_used"] == "cache"
    assert job["draft"]["title"] == RESPONSES["tiktok"]["title"]


def test_daily_limit_of_15(client: TestClient, repo: FakeImportRepo, queue: FakeQueue) -> None:
    for i in range(15):
        assert (
            client.post(IMPORT, json={"url": f"https://www.tiktok.com/@c/video/{i}"}).status_code
            == 202
        )
    r = client.post(IMPORT, json={"url": "https://www.tiktok.com/@c/video/99"})
    assert r.status_code == 429
    assert r.json()["error"]["code"] == "rate_limited"
    assert len(queue.rows) == 15
    # A cached URL is still served after the limit is reached.
    repo.cache[normalize_url("https://www.tiktok.com/@c/video/7").url_hash] = draft_result()
    assert client.post(IMPORT, json={"url": "https://www.tiktok.com/@c/video/7"}).status_code == 200


def test_limit_is_per_user_and_configurable(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IMPORTS_PER_DAY", "1")
    get_settings.cache_clear()
    try:
        assert client.post(IMPORT, json={"url": TIKTOK}).status_code == 202
        assert client.post(IMPORT, json={"url": TIKTOK + "&x=1"}).status_code == 429
        client.app.dependency_overrides[current_user] = lambda: str(OTHER)  # type: ignore[attr-defined]
        assert client.post(IMPORT, json={"url": TIKTOK}).status_code == 202
    finally:
        get_settings.cache_clear()


def test_failed_enqueue_refunds_the_allowance(client: TestClient, repo: FakeImportRepo) -> None:
    class Broken(FakeQueue):
        async def enqueue(self, *a: Any, **k: Any) -> uuid.UUID:
            raise RuntimeError("db down")

    client.app.dependency_overrides[get_job_queue] = lambda: Broken()  # type: ignore[attr-defined]
    c = TestClient(client.app, raise_server_exceptions=False)
    assert c.post(IMPORT, json={"url": TIKTOK}).status_code == 500
    assert sum(repo.counts.values()) == 0


@pytest.mark.parametrize(
    ("url", "code"),
    [
        ("ftp://www.tiktok.com/x", "unsupported_scheme"),
        ("http://127.0.0.1/admin", "blocked_host"),
        ("http://localhost/recipe", "blocked_host"),
        ("http://printer.local/recipe", "blocked_host"),
        ("https://www.tiktok.com:8080/@a/video/1", "invalid_url"),
    ],
)
def test_bad_urls_are_400_and_cost_nothing(
    client: TestClient, repo: FakeImportRepo, queue: FakeQueue, url: str, code: str
) -> None:
    r = client.post(IMPORT, json={"url": url})
    assert r.status_code == 400 and r.json()["error"]["code"] == code
    assert queue.rows == {} and repo.counts == {}


def test_web_url_is_accepted_and_counts_against_the_limit(
    client: TestClient, repo: FakeImportRepo, queue: FakeQueue
) -> None:
    r = client.post(IMPORT, json={"url": "https://recipes.example/lemon-chicken?utm_source=x"})
    assert r.status_code == 202 and r.json()["cached"] is False
    payload = next(iter(queue.rows.values())).payload
    assert payload["url"] == "https://recipes.example/lemon-chicken"
    assert sum(repo.counts.values()) == 1


def test_web_url_cache_hit_is_200_and_free(client: TestClient, repo: FakeImportRepo) -> None:
    url = "https://recipes.example/lemon-chicken"
    repo.cache[normalize_url(url).url_hash] = {**draft_result(), "platform": "web"}
    r = client.post(IMPORT, json={"url": url + "?fbclid=1"})
    assert r.status_code == 200 and r.json()["cached"] is True
    assert repo.counts == {}


def test_web_url_is_rate_limited_like_video(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IMPORTS_PER_DAY", "1")
    get_settings.cache_clear()
    try:
        assert client.post(IMPORT, json={"url": "https://recipes.example/a"}).status_code == 202
        r = client.post(IMPORT, json={"url": "https://recipes.example/b"})
        assert r.status_code == 429 and r.json()["error"]["code"] == "rate_limited"
    finally:
        get_settings.cache_clear()


def test_private_dns_answer_is_400(client: TestClient, queue: FakeQueue) -> None:
    async def private(host: str) -> list[str]:
        return ["93.184.216.34", "192.168.0.10"]

    client.app.dependency_overrides[get_resolver] = lambda: private  # type: ignore[attr-defined]
    r = client.post(IMPORT, json={"url": TIKTOK})
    assert r.status_code == 400 and r.json()["error"]["code"] == "blocked_host"
    assert queue.rows == {}


def test_missing_url_is_422(client: TestClient) -> None:
    assert client.post(IMPORT, json={}).status_code == 422
    assert client.post(IMPORT, json={"url": ""}).status_code == 422


def test_requires_auth() -> None:
    app = create_app()
    c = TestClient(app)
    assert c.post(IMPORT, json={"url": TIKTOK}).status_code == 401
    assert c.get(f"/v1/jobs/{uuid.uuid4()}").status_code == 401


# --- GET /jobs/{id} -----------------------------------------------------------------------


def add(repo: FakeImportRepo, owner: uuid.UUID, status: str, **kw: Any) -> uuid.UUID:
    jid = uuid.uuid4()
    repo.add_job(owner, JobRow(jid, status, kw.get("result"), kw.get("error")))
    return jid


def test_job_succeeded_exposes_the_draft(client: TestClient, repo: FakeImportRepo) -> None:
    jid = add(repo, USER, "succeeded", result=draft_result())
    body = client.get(f"/v1/jobs/{jid}").json()
    assert body["status"] == "succeeded" and body["tier"] == 1
    assert body["draft"]["ingredients"][0]["match_status"] == "unmatched"
    assert body["extraction_confidence"] == 0.9 and body["needs_tier2"] is False
    assert body["error"] is None


@pytest.mark.parametrize("status", ["queued", "running"])
def test_job_in_flight_has_no_draft(client: TestClient, repo: FakeImportRepo, status: str) -> None:
    body = client.get(f"/v1/jobs/{add(repo, USER, status)}").json()
    assert body["status"] == status and body["draft"] is None


def test_failed_job_reports_code_and_message(client: TestClient, repo: FakeImportRepo) -> None:
    raw = "SourceError: PRIVATE_VIDEO: This video is private. Paste the caption instead."
    body = client.get(f"/v1/jobs/{add(repo, USER, 'failed', error=raw)}").json()
    assert body["status"] == "failed" and body["error_code"] == "PRIVATE_VIDEO"
    assert body["error"] == "This video is private. Paste the caption instead."
    assert body["draft"] is None


def test_internal_error_text_is_not_leaked(client: TestClient, repo: FakeImportRepo) -> None:
    raw = "TransientJobError: video host rate-limited or unreachable at 10.0.0.1"
    body = client.get(f"/v1/jobs/{add(repo, USER, 'failed', error=raw)}").json()
    assert body["error_code"] == "EXTRACTION_FAILED" and "10.0.0.1" not in body["error"]


def test_other_users_job_is_404(client: TestClient, repo: FakeImportRepo) -> None:
    jid = add(repo, OTHER, "succeeded", result=draft_result())
    r = client.get(f"/v1/jobs/{jid}")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    assert client.get(f"/v1/jobs/{uuid.uuid4()}").status_code == 404
    assert client.get("/v1/jobs/not-a-uuid").status_code == 422


def test_split_error() -> None:
    assert split_error(None) == (None, None)
    assert split_error("SourceError: NOT_A_RECIPE: Nope") == ("NOT_A_RECIPE", "Nope")
    assert split_error("PermanentJobError: no handler for kind x")[0] == "EXTRACTION_FAILED"
    assert datetime.now(UTC)  # keep import used
