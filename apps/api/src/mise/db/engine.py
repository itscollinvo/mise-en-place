"""Async SQLAlchemy engine built lazily from DATABASE_URL."""

from functools import lru_cache

from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from mise.config import get_settings
from mise.errors import ApiError


def to_async_url(url: str) -> str:
    """Force the asyncpg driver whatever scheme the connection string uses."""
    parsed = make_url(url)
    if parsed.drivername in ("postgres", "postgresql", "postgresql+psycopg2"):
        parsed = parsed.set(drivername="postgresql+asyncpg")
    return parsed.render_as_string(hide_password=False)


@lru_cache
def get_engine() -> AsyncEngine:
    url = get_settings().DATABASE_URL
    if not url:
        raise ApiError(503, "database_unavailable", "Database is not configured")
    return create_async_engine(
        to_async_url(url),
        pool_pre_ping=True,
        # Supabase's pooler runs pgbouncer in transaction mode, which breaks prepared statements.
        connect_args={"statement_cache_size": 0},
    )


@lru_cache
def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), expire_on_commit=False)
