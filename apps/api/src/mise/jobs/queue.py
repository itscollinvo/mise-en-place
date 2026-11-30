"""Postgres job queue on the `jobs` table using FOR UPDATE SKIP LOCKED (SSD 1.2, 4.5).

The worker connects with the service role (RLS does not apply); `jobs` has no policies for anon
or authenticated. Payloads may hold user data: never log them.
"""

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mise.jobs.rules import (
    DEFAULT_LEASE_SECONDS,
    DEFAULT_MAX_ATTEMPTS,
    decide_failure,
    truncate_error,
)


@dataclass(frozen=True)
class Job:
    id: uuid.UUID
    kind: str
    payload: dict[str, Any] = field(repr=False)
    user_id: uuid.UUID | None
    attempts: int


FailOutcome = Literal["retried", "failed"]


class JobQueue(Protocol):
    async def enqueue(
        self,
        kind: str,
        payload: dict[str, Any],
        user_id: uuid.UUID | None = None,
        run_after: datetime | None = None,
    ) -> uuid.UUID: ...

    async def claim_next(self, worker_id: str) -> Job | None: ...

    async def complete(self, job_id: uuid.UUID, result: dict[str, Any] | None = None) -> None: ...

    async def fail(self, job_id: uuid.UUID, error: str, permanent: bool = False) -> FailOutcome: ...

    async def reclaim_expired(self) -> tuple[int, int]:
        """Return (requeued, failed) counts for jobs whose lease expired."""
        ...


_CLAIM = text(
    """
    update jobs set status = 'running', locked_at = now(), locked_by = :wid,
        lease_expires_at = now() + make_interval(secs => :lease), attempts = attempts + 1
    where id = (
        select id from jobs
        where not done and run_after <= now()
          and (status = 'queued' or (status = 'running' and lease_expires_at < now()))
        order by run_after, id
        for update skip locked
        limit 1
    )
    returning id, kind::text as kind, payload, user_id, attempts
    """
)


class PgJobQueue:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
    ) -> None:
        self._sessionmaker = sessionmaker
        self.max_attempts = max_attempts
        self.lease_seconds = lease_seconds

    async def enqueue(
        self,
        kind: str,
        payload: dict[str, Any],
        user_id: uuid.UUID | None = None,
        run_after: datetime | None = None,
    ) -> uuid.UUID:
        stmt = text(
            """
            insert into jobs (kind, payload, user_id, run_after)
            values (cast(:kind as job_kind), cast(:payload as jsonb), :user_id,
                    coalesce(cast(:run_after as timestamptz), now()))
            returning id
            """
        )
        async with self._sessionmaker.begin() as session:
            result = await session.execute(
                stmt,
                {
                    "kind": kind,
                    "payload": json.dumps(payload),
                    "user_id": user_id,
                    "run_after": run_after,
                },
            )
            job_id: uuid.UUID = result.scalar_one()
            return job_id

    async def claim_next(self, worker_id: str) -> Job | None:
        async with self._sessionmaker.begin() as session:
            result = await session.execute(_CLAIM, {"wid": worker_id, "lease": self.lease_seconds})
            row = result.mappings().first()
        if row is None:
            return None
        payload = row["payload"]
        if isinstance(payload, str):
            payload = json.loads(payload)
        return Job(
            id=row["id"],
            kind=row["kind"],
            payload=payload or {},
            user_id=row["user_id"],
            attempts=row["attempts"],
        )

    async def complete(self, job_id: uuid.UUID, result: dict[str, Any] | None = None) -> None:
        stmt = text(
            """
            update jobs set status = 'succeeded', done = true, result = cast(:result as jsonb),
                error = null, locked_at = null, locked_by = null, lease_expires_at = null
            where id = :id and status = 'running'
            """
        )
        async with self._sessionmaker.begin() as session:
            await session.execute(stmt, {"id": job_id, "result": json.dumps(result)})

    async def fail(self, job_id: uuid.UUID, error: str, permanent: bool = False) -> FailOutcome:
        error = truncate_error(error)
        async with self._sessionmaker.begin() as session:
            row = (
                await session.execute(
                    text(
                        "select attempts from jobs where id = :id and status = 'running' for update"
                    ),
                    {"id": job_id},
                )
            ).first()
            if row is None:
                return "failed"
            decision = decide_failure(row[0], self.max_attempts, permanent)
            if decision.action == "retry":
                await session.execute(
                    text(
                        """
                        update jobs set status = 'queued', error = :error,
                            run_after = now() + make_interval(secs => :delay),
                            locked_at = null, locked_by = null, lease_expires_at = null
                        where id = :id
                        """
                    ),
                    {"id": job_id, "error": error, "delay": decision.delay_seconds},
                )
                return "retried"
            await session.execute(
                text(
                    """
                    update jobs set status = 'failed', done = true, error = :error,
                        locked_at = null, locked_by = null, lease_expires_at = null
                    where id = :id
                    """
                ),
                {"id": job_id, "error": error},
            )
            return "failed"

    async def reclaim_expired(self) -> tuple[int, int]:
        """Return crashed workers' jobs to the queue, or fail them once attempts are used up."""
        params = {"max": self.max_attempts}
        async with self._sessionmaker.begin() as session:
            failed = await session.execute(
                text(
                    """
                    update jobs set status = 'failed', done = true,
                        error = 'lease expired after max attempts',
                        locked_at = null, locked_by = null, lease_expires_at = null
                    where status = 'running' and lease_expires_at < now() and attempts >= :max
                    """
                ),
                params,
            )
            requeued = await session.execute(
                text(
                    """
                    update jobs set status = 'queued',
                        locked_at = null, locked_by = null, lease_expires_at = null
                    where status = 'running' and lease_expires_at < now() and attempts < :max
                    """
                ),
                params,
            )
        return int(requeued.rowcount), int(failed.rowcount)  # type: ignore[attr-defined]
