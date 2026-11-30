"""Supabase JWT verification via JWKS."""

from functools import lru_cache
from typing import Annotated

import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import PyJWKClient

from mise.config import Settings, get_settings
from mise.errors import ApiError

_bearer = HTTPBearer(auto_error=False)
_ALGORITHMS = ["RS256", "ES256"]
_JWKS_CACHE_SECONDS = 600


def _unauthorized(message: str) -> ApiError:
    return ApiError(401, "unauthorized", message, headers={"WWW-Authenticate": "Bearer"})


@lru_cache
def get_jwk_client() -> PyJWKClient:
    """JWKS client; keys are cached for 10 minutes."""
    return PyJWKClient(
        get_settings().jwks_url, cache_keys=True, lifespan=_JWKS_CACHE_SECONDS, timeout=5
    )


def current_user(
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> str:
    if creds is None or not creds.credentials:
        raise _unauthorized("Missing bearer token")
    try:
        key = get_jwk_client().get_signing_key_from_jwt(creds.credentials)
        claims = jwt.decode(
            creds.credentials,
            key.key,
            algorithms=_ALGORITHMS,
            audience=settings.SUPABASE_JWT_AUDIENCE,
            options={"require": ["exp", "sub", "aud"]},
        )
    except jwt.ExpiredSignatureError:
        raise _unauthorized("Token expired") from None
    except jwt.InvalidAudienceError:
        raise _unauthorized("Invalid token audience") from None
    except jwt.PyJWKClientError:
        raise _unauthorized("Unable to verify token") from None
    except jwt.InvalidTokenError:
        raise _unauthorized("Invalid token") from None
    return str(claims["sub"])
