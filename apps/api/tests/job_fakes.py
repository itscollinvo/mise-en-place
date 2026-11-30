"""In-memory JobQueue that applies the same pure rules as PgJobQueue."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from mise.jobs.queue import AwaitingInput, FailOutcome, Job, JobResult
from mise.jobs.rules import (
    DEFAULT_LEASE_SECONDS,
    decide_failure,
    lease_expired,
    reclaim_action,
    truncate_error,
)


class Row:
    def __init__(self, kind: str, payload: dict[str, Any], run_after: datetime) -> None:
        self.id = uuid.uuid4()
        self.kind = kind
        self.payload = payload
        self.run_after = run_after
        self.status = "queued"
        self.attempts = 0
        self.lease_expires_at: datetime | None = None
        self.error: str | None = None
        self.result: dict[str, Any] | None = None


class FakeQueue:
    def __init__(self, max_attempts: int = 5, lease_seconds: int = DEFAULT_LEASE_SECONDS) -> None:
        self.rows: dict[uuid.UUID, Row] = {}
        self.max_attempts = max_attempts
        self.lease_seconds = lease_seconds
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)

    async def enqueue(
        self,
        kind: str,
        payload: dict[str, Any],
        user_id: uuid.UUID | None = None,
        run_after: datetime | None = None,
    ) -> uuid.UUID:
        row = Row(kind, payload, run_after or self.now)
        self.rows[row.id] = row
        return row.id

    async def claim_next(self, worker_id: str) -> Job | None:
        due = [
            r
            for r in self.rows.values()
            if r.run_after <= self.now
            and r.attempts < self.max_attempts
            and (
                r.status == "queued"
                or (r.status == "running" and lease_expired(r.lease_expires_at, self.now))
            )
        ]
        if not due:
            return None
        row = min(due, key=lambda r: r.run_after)
        row.status = "running"
        row.attempts += 1
        row.lease_expires_at = self.now + timedelta(seconds=self.lease_seconds)
        return Job(row.id, row.kind, row.payload, None, row.attempts)

    async def complete(
        self, job_id: uuid.UUID, result: JobResult = None, *, claimed_at: datetime | None = None
    ) -> None:
        row = self.rows[job_id]
        row.lease_expires_at = None
        if isinstance(result, AwaitingInput):
            row.status, row.result, row.error = "needs_input", result.result, result.error
        else:
            row.status, row.result, row.error = "succeeded", result, None

    async def fail(
        self,
        job_id: uuid.UUID,
        error: str,
        permanent: bool = False,
        *,
        claimed_at: datetime | None = None,
    ) -> FailOutcome:
        row = self.rows[job_id]
        row.error = truncate_error(error)
        row.lease_expires_at = None
        decision = decide_failure(row.attempts, self.max_attempts, permanent)
        if decision.action == "retry":
            row.status = "queued"
            row.run_after = self.now + timedelta(seconds=decision.delay_seconds)
            return "retried"
        row.status = "failed"
        return "failed"

    async def reclaim_expired(self) -> tuple[int, int]:
        requeued = failed = 0
        for row in self.rows.values():
            if row.status == "running" and lease_expired(row.lease_expires_at, self.now):
                row.lease_expires_at = None
                if reclaim_action(row.attempts, self.max_attempts) == "fail":
                    row.status, row.error = "failed", "lease expired after max attempts"
                    failed += 1
                else:
                    row.status = "queued"
                    requeued += 1
        return requeued, failed
