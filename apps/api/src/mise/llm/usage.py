"""Token accounting in `usage_counters` (the table is created by the Supabase migration)."""

import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import date

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from mise.db.models import UsageCounter

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


class UsageStore:
    def __init__(self, session_factory: SessionFactory) -> None:
        self._session_factory = session_factory

    async def tokens_used(self, user_id: uuid.UUID, day: date) -> int:
        stmt = select(UsageCounter.llm_input_tokens + UsageCounter.llm_output_tokens).where(
            UsageCounter.user_id == user_id, UsageCounter.day == day
        )
        async with self._session_factory() as session:
            return int(await session.scalar(stmt) or 0)

    async def record(
        self, user_id: uuid.UUID, day: date, input_tokens: int, output_tokens: int
    ) -> None:
        stmt = insert(UsageCounter).values(
            user_id=user_id,
            day=day,
            llm_input_tokens=input_tokens,
            llm_output_tokens=output_tokens,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=[UsageCounter.user_id, UsageCounter.day],
            set_={
                "llm_input_tokens": UsageCounter.llm_input_tokens + stmt.excluded.llm_input_tokens,
                "llm_output_tokens": UsageCounter.llm_output_tokens
                + stmt.excluded.llm_output_tokens,
            },
        )
        async with self._session_factory() as session:
            await session.execute(stmt)
            await session.commit()
