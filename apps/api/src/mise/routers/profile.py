"""Profile endpoints. Ownership is enforced here: the id always comes from the verified JWT."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends

from mise.auth import current_user
from mise.db.profiles import ProfileRepo, get_profile_repo
from mise.errors import ApiError
from mise.schemas.profile import ProfileIn, ProfileOut

router = APIRouter(prefix="/v1", tags=["profile"])

# The API uses the service role (RLS does not apply), so every query is scoped to this id.
UserId = Annotated[str, Depends(current_user)]
Repo = Annotated[ProfileRepo, Depends(get_profile_repo)]


def _uid(user_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(user_id)
    except ValueError:
        raise ApiError(401, "unauthorized", "Invalid token subject") from None


@router.get("/profile", operation_id="getProfile")
async def get_profile(user_id: UserId, repo: Repo) -> ProfileOut:
    profile = await repo.get(_uid(user_id))
    if profile is None:
        raise ApiError(404, "not_found", "Profile not found")
    return profile


@router.put("/profile", operation_id="putProfile")
async def put_profile(body: ProfileIn, user_id: UserId, repo: Repo) -> ProfileOut:
    return await repo.upsert(_uid(user_id), body)
