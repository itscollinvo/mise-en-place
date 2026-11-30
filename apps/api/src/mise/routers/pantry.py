"""Pantry endpoints. The owner always comes from the verified JWT; an item that is not the
caller's is a 404 (never 403) with the same body as a missing one. Ingredient names are never
logged, only counts."""

import base64
import binascii
import json
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from mise.auth import current_user
from mise.db.pantry import DuplicatePantryItem, PantryRepo, UnknownIngredient, get_pantry_repo
from mise.errors import ApiError
from mise.log import get_logger
from mise.schemas.pantry import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    PantryItemIn,
    PantryItemOut,
    PantryItemPatch,
    PantryList,
)

router = APIRouter(prefix="/v1", tags=["pantry"])
log = get_logger("mise.pantry")

UserId = Annotated[str, Depends(current_user)]
Repo = Annotated[PantryRepo, Depends(get_pantry_repo)]


def _uid(user_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(user_id)
    except ValueError:
        raise ApiError(401, "unauthorized", "Invalid token subject") from None


def _not_found() -> ApiError:
    return ApiError(404, "not_found", "Pantry item not found")


def encode_cursor(name: str, item_id: uuid.UUID) -> str:
    raw = json.dumps({"n": name, "i": str(item_id)})
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(token: str) -> tuple[str, uuid.UUID]:
    try:
        data = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
        return str(data["n"]), uuid.UUID(data["i"])
    except (binascii.Error, ValueError, KeyError, TypeError) as exc:
        raise ApiError(400, "bad_request", "Invalid cursor") from exc


@router.get("/pantry", operation_id="listPantry")
async def list_pantry(
    user_id: UserId,
    repo: Repo,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> PantryList:
    after = decode_cursor(cursor) if cursor else None
    rows = await repo.list_page(_uid(user_id), limit + 1, after)
    page = rows[:limit]
    more = len(rows) > limit
    next_cursor = encode_cursor(page[-1].name, page[-1].id) if more else None
    return PantryList(items=page, next_cursor=next_cursor)


@router.post("/pantry", operation_id="addPantryItem", status_code=201)
async def add_pantry_item(body: PantryItemIn, user_id: UserId, repo: Repo) -> PantryItemOut:
    try:
        item = await repo.create(_uid(user_id), body)
    except UnknownIngredient:
        raise ApiError(404, "not_found", "Ingredient not found") from None
    except DuplicatePantryItem:
        raise ApiError(409, "conflict", "Ingredient is already in the pantry") from None
    log.info("pantry_item_added", pantry_item_id=str(item.id))
    return item


@router.patch("/pantry/{item_id}", operation_id="updatePantryItem")
async def update_pantry_item(
    item_id: uuid.UUID, body: PantryItemPatch, user_id: UserId, repo: Repo
) -> PantryItemOut:
    item = await repo.update(_uid(user_id), item_id, body)
    if item is None:
        raise _not_found()
    log.info("pantry_item_updated", pantry_item_id=str(item_id))
    return item


@router.delete("/pantry/{item_id}", operation_id="deletePantryItem", status_code=204)
async def delete_pantry_item(item_id: uuid.UUID, user_id: UserId, repo: Repo) -> Response:
    if not await repo.delete(_uid(user_id), item_id):
        raise _not_found()
    log.info("pantry_item_deleted", pantry_item_id=str(item_id))
    return Response(status_code=204)
