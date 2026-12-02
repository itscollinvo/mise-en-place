"""Pure queue rules, shared by the Postgres queue and the test fakes (SSD 4.5)."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_LEASE_SECONDS = 480  # reclaim stuck jobs after 8 minutes (SSD says 5; Tier 2 needs more)
BACKOFF_BASE_SECONDS = 10
MAX_ERROR_LENGTH = 500


def backoff_seconds(attempts: int) -> int:
    """run_after = now() + 2^attempts * 10s, where attempts counts claims so far (>= 1)."""
    return int(2 ** max(attempts, 0) * BACKOFF_BASE_SECONDS)


@dataclass(frozen=True)
class FailureDecision:
    action: Literal["retry", "fail"]
    delay_seconds: int = 0


def decide_failure(attempts: int, max_attempts: int, permanent: bool) -> FailureDecision:
    if permanent or attempts >= max_attempts:
        return FailureDecision("fail")
    return FailureDecision("retry", backoff_seconds(attempts))


def lease_expired(lease_expires_at: datetime | None, now: datetime) -> bool:
    return lease_expires_at is not None and lease_expires_at < now


def reclaim_action(attempts: int, max_attempts: int) -> Literal["requeue", "fail"]:
    """What to do with a running job whose lease expired (mirrors reclaim_expired's SQL)."""
    return "fail" if attempts >= max_attempts else "requeue"


def truncate_error(message: str) -> str:
    return message[:MAX_ERROR_LENGTH]
