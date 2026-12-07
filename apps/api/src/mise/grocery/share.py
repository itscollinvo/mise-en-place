"""Share tokens for a grocery list (SSD 7, 10): 32 random bytes, URL-safe, valid for 7 days.

A token is a bearer secret. It is never logged, never put in an error message and never compared
with anything but the database's unique index.
"""

import re
import secrets
from datetime import timedelta

SHARE_TTL = timedelta(days=7)
_TOKEN_BYTES = 32
# token_urlsafe(32) is 43 characters of base64url without padding.
_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{43}")


def new_share_token() -> str:
    return secrets.token_urlsafe(_TOKEN_BYTES)


def is_share_token(value: str) -> bool:
    """Whether `value` has the shape of a token we issue. Anything else is not looked up, so a
    hand-written share_token value in the table can never be matched."""
    return _TOKEN_RE.fullmatch(value) is not None
