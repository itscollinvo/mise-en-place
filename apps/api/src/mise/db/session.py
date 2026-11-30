"""Async session dependency.

SECURITY: the API connects with the service role, so Postgres RLS does NOT apply to these
sessions. Every query MUST filter on the user_id taken from the verified JWT (`current_user`),
never from request input. Forgetting this leaks other users' data.
"""

from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession

from mise.db.engine import get_sessionmaker


async def get_session() -> AsyncIterator[AsyncSession]:
    async with get_sessionmaker()() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
