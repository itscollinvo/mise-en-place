"""Import persistence: the daily import counter, the URL-hash draft cache and job reads.

Extraction jobs live in the generic `jobs` table (`kind = 'extract_recipe'`): the payload holds
`{"url", "url_hash"}` and the finished draft is `result`. Every read filters on the caller's
user_id (the API uses the service role, so RLS does not apply), except the draft cache, which is
deliberately shared across users (drafts hold recipe facts only, SSD 4.2).
"""

import json
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from typing import Annotated, Any, Protocol

from fastapi import Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from mise.db.engine import get_sessionmaker
from mise.db.session import get_session
from mise.jobs.queue import JobQueue, PgJobQueue

KIND = "extract_recipe"


@dataclass(frozen=True)
class JobRow:
    id: uuid.UUID
    status: str
    result: dict[str, Any] | None
    error: str | None


class ImportRepo(Protocol):
    async def find_cached_result(self, url_hash: str, since: datetime) -> dict[str, Any] | None:
        """The newest succeeded, non-copied draft result for this URL hash from any user."""
        ...

    async def try_consume_import(self, user_id: uuid.UUID, day: date, limit: int) -> bool:
        """Count one import for `day`; False (and no change) when `limit` is already reached."""
        ...

    async def refund_import(self, user_id: uuid.UUID, day: date) -> None: ...

    async def create_succeeded_job(
        self, user_id: uuid.UUID, payload: dict[str, Any], result: dict[str, Any]
    ) -> uuid.UUID: ...

    async def get_job(self, user_id: uuid.UUID, job_id: uuid.UUID) -> JobRow | None:
        """The caller's own extraction job, or None (also when it belongs to someone else)."""
        ...


def _json(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


class SqlImportRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find_cached_result(self, url_hash: str, since: datetime) -> dict[str, Any] | None:
        row = (
            await self._session.execute(
                text(
                    """
                    select result from jobs
                    where kind = cast(:kind as job_kind) and status = 'succeeded'
                      and payload->>'url_hash' = :h and run_after >= :since
                      and result->'draft' is not null
                      and coalesce(result->>'cached', 'false') <> 'true'
                    order by run_after desc limit 1
                    """
                ),
                {"kind": KIND, "h": url_hash, "since": since},
            )
        ).first()
        return None if row is None else dict(_json(row[0]))

    async def try_consume_import(self, user_id: uuid.UUID, day: date, limit: int) -> bool:
        row = (
            await self._session.execute(
                text(
                    """
                    insert into usage_counters (user_id, day, imports) values (:u, :d, 1)
                    on conflict (user_id, day) do update set imports = usage_counters.imports + 1
                    where usage_counters.imports < :limit
                    returning imports
                    """
                ),
                {"u": user_id, "d": day, "limit": limit},
            )
        ).first()
        await self._session.commit()
        return row is not None

    async def refund_import(self, user_id: uuid.UUID, day: date) -> None:
        await self._session.execute(
            text(
                "update usage_counters set imports = greatest(imports - 1, 0) "
                "where user_id = :u and day = :d"
            ),
            {"u": user_id, "d": day},
        )
        await self._session.commit()

    async def create_succeeded_job(
        self, user_id: uuid.UUID, payload: dict[str, Any], result: dict[str, Any]
    ) -> uuid.UUID:
        job_id: uuid.UUID = (
            await self._session.execute(
                text(
                    """
                    insert into jobs (kind, payload, user_id, status, done, result)
                    values (cast(:kind as job_kind), cast(:payload as jsonb), :u, 'succeeded',
                            true, cast(:result as jsonb))
                    returning id
                    """
                ),
                {
                    "kind": KIND,
                    "payload": json.dumps(payload),
                    "u": user_id,
                    "result": json.dumps(result),
                },
            )
        ).scalar_one()
        await self._session.commit()
        return job_id

    async def get_job(self, user_id: uuid.UUID, job_id: uuid.UUID) -> JobRow | None:
        row = (
            await self._session.execute(
                text(
                    """
                    select id, status, result, error from jobs
                    where id = :id and user_id = :u and kind = cast(:kind as job_kind)
                    """
                ),
                {"id": job_id, "u": user_id, "kind": KIND},
            )
        ).first()
        if row is None:
            return None
        result = _json(row.result)
        return JobRow(row.id, row.status, dict(result) if result else None, row.error)


def get_import_repo(session: Annotated[AsyncSession, Depends(get_session)]) -> ImportRepo:
    return SqlImportRepo(session)


def get_job_queue() -> JobQueue:
    return PgJobQueue(get_sessionmaker())
