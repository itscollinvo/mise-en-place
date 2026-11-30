import time
from collections.abc import Iterator
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from mise import auth
from mise.config import get_settings
from mise.log import REDACTED, redact_sensitive
from mise.main import create_app

AUD = "authenticated"


class _Key:
    def __init__(self, key: Any) -> None:
        self.key = key


class _StubJwkClient:
    def __init__(self, public_key: Any) -> None:
        self._key = _Key(public_key)

    def get_signing_key_from_jwt(self, _token: str) -> _Key:
        return self._key


@pytest.fixture(scope="module")
def private_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def client(private_key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("SUPABASE_URL", "http://stub.invalid")
    get_settings.cache_clear()
    stub = _StubJwkClient(private_key.public_key())
    monkeypatch.setattr(auth, "get_jwk_client", lambda: stub)
    yield TestClient(create_app())
    get_settings.cache_clear()


def make_token(private_key: rsa.RSAPrivateKey, **overrides: Any) -> str:
    claims: dict[str, Any] = {
        "sub": "user-123",
        "aud": AUD,
        "exp": int(time.time()) + 300,
    }
    claims.update(overrides)
    return jwt.encode(claims, private_key, algorithm="RS256", headers={"kid": "k1"})


def assert_unauthorized(response: Any) -> None:
    assert response.status_code == 401
    body = response.json()
    assert body["error"]["code"] == "unauthorized"
    assert body["error"]["message"]


def test_health(client: TestClient) -> None:
    response = client.get("/v1/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_me_valid_token(client: TestClient, private_key: rsa.RSAPrivateKey) -> None:
    token = make_token(private_key)
    response = client.get("/v1/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    assert response.json() == {"id": "user-123"}


def test_me_expired(client: TestClient, private_key: rsa.RSAPrivateKey) -> None:
    token = make_token(private_key, exp=int(time.time()) - 60)
    assert_unauthorized(client.get("/v1/me", headers={"Authorization": f"Bearer {token}"}))


def test_me_wrong_audience(client: TestClient, private_key: rsa.RSAPrivateKey) -> None:
    token = make_token(private_key, aud="other")
    assert_unauthorized(client.get("/v1/me", headers={"Authorization": f"Bearer {token}"}))


def test_me_wrong_signature(client: TestClient) -> None:
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    token = make_token(other)
    assert_unauthorized(client.get("/v1/me", headers={"Authorization": f"Bearer {token}"}))


def test_me_missing_header(client: TestClient) -> None:
    assert_unauthorized(client.get("/v1/me"))


def test_me_malformed(client: TestClient) -> None:
    assert_unauthorized(client.get("/v1/me", headers={"Authorization": "Bearer not-a-jwt"}))


def test_not_found_uses_error_shape(client: TestClient) -> None:
    response = client.get("/v1/nope")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_redaction_removes_sensitive_values() -> None:
    event = {
        "event": "profile_updated",
        "allergies": ["peanut"],
        "Diet": "vegan",
        "dislikes": ["cilantro"],
        "access_token": "abc",
        "client_secret": "xyz",
        "nested": {"refresh_token": "t", "ok": 1},
        "zip": "02139",
    }
    out = redact_sensitive(None, "info", dict(event))
    for key in ("allergies", "Diet", "dislikes", "access_token", "client_secret"):
        assert out[key] == REDACTED
    assert out["nested"] == {"refresh_token": REDACTED, "ok": 1}
    assert out["zip"] == "02139"
    assert "peanut" not in str(out) and "abc" not in str(out)
