"""Profile persistence. Every method takes the user id from the verified JWT (never the body)."""

import uuid
from typing import Annotated, Protocol

from fastapi import Depends
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from mise.db.models import Profile
from mise.db.session import get_session
from mise.schemas.profile import ProfileIn, ProfileOut


class ProfileRepo(Protocol):
    async def get(self, user_id: uuid.UUID) -> ProfileOut | None: ...

    async def upsert(self, user_id: uuid.UUID, data: ProfileIn) -> ProfileOut: ...


class SqlProfileRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, user_id: uuid.UUID) -> ProfileOut | None:
        row = await self._session.scalar(select(Profile).where(Profile.id == user_id))
        return ProfileOut.model_validate(row) if row else None

    async def upsert(self, user_id: uuid.UUID, data: ProfileIn) -> ProfileOut:
        values = data.model_dump(mode="json")
        values["dislikes"] = list(data.dislikes)
        ins = insert(Profile).values(id=user_id, onboarded_at=func.now(), **values)
        stmt = ins.on_conflict_do_update(
            index_elements=[Profile.id],
            set_={
                **values,
                "onboarded_at": func.coalesce(Profile.onboarded_at, func.now()),
                "updated_at": func.now(),
            },
        ).returning(Profile)
        row = await self._session.scalar(stmt, execution_options={"populate_existing": True})
        assert row is not None
        return ProfileOut.model_validate(row)


def get_profile_repo(session: Annotated[AsyncSession, Depends(get_session)]) -> ProfileRepo:
    return SqlProfileRepo(session)
