"""Planner endpoints. Read-only; the owner always comes from the verified JWT."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends

from mise.auth import current_user
from mise.db.planner_pool import PoolRepo, get_pool_repo
from mise.db.profiles import ProfileRepo, get_profile_repo
from mise.errors import ApiError
from mise.log import get_logger
from mise.planner.pool import PoolProfile, build_pool
from mise.schemas.planner import ExcludedCounts, PoolOut

router = APIRouter(prefix="/v1/planner", tags=["planner"])

UserId = Annotated[str, Depends(current_user)]
Pool = Annotated[PoolRepo, Depends(get_pool_repo)]
Profiles = Annotated[ProfileRepo, Depends(get_profile_repo)]


@router.get("/pool", operation_id="getPlannerPool")
async def get_pool(user_id: UserId, pool_repo: Pool, profiles: Profiles) -> PoolOut:
    try:
        uid = uuid.UUID(user_id)
    except ValueError:
        raise ApiError(401, "unauthorized", "Invalid token subject") from None
    profile = await profiles.get(uid)
    if profile is None:
        raise ApiError(404, "not_found", "Profile not found")
    recipes, catalog = await pool_repo.load(uid)
    result = build_pool(
        recipes,
        PoolProfile(
            user_id=uid,
            allergies=frozenset(profile.allergies),
            diet=frozenset(profile.diet),
            dislikes=frozenset(profile.dislikes),
            max_cook_minutes=profile.max_cook_minutes,
        ),
        catalog,
    )
    counts = result.counts()
    # Counts only: never allergy values, diet, or ingredient names.
    get_logger("mise.planner").info(
        "pool_built", eligible=len(result.eligible), excluded=len(result.excluded)
    )
    return PoolOut(
        eligible_count=len(result.eligible),
        eligible_recipe_ids=[r.id for r in result.eligible],
        excluded=ExcludedCounts(**counts),
    )
