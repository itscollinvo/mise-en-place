"""Grocery list endpoints (SSD 7, JYR-37). The owner always comes from the verified JWT.

A plan or item that is not the caller's is a 404 with the same body as a missing one. Building a
list uses the user's price overrides, the cached regional prices and the national seed only: it
never calls a model.

`GET /v1/share/{token}` is the one public endpoint: no auth, read-only, and it answers 404 for an
unknown, malformed, revoked or expired token alike. The token is a secret: it is never logged and
the response is not cacheable. (The access log of the server in front of the API sees the URL;
see the PR notes.)
"""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from mise.auth import current_user
from mise.db.grocery import SqlGroceryRepo
from mise.db.pantry import SqlPantryRepo
from mise.db.prices import SqlPriceRepo
from mise.db.profiles import SqlProfileRepo
from mise.db.recipes import SqlRecipeRepo
from mise.db.session import get_session
from mise.errors import ApiError
from mise.grocery.export import to_csv, to_text
from mise.grocery.service import GroceryError, GroceryService
from mise.log import get_logger
from mise.schemas.grocery import (
    GroceryItemOut,
    GroceryItemPatch,
    GroceryListOut,
    GroceryShareOut,
    SharedGroceryListOut,
    item_out,
    list_out,
    share_out,
    shared_out,
)

router = APIRouter(prefix="/v1", tags=["grocery"])
log = get_logger("mise.grocery")


def get_grocery_service(session: Annotated[AsyncSession, Depends(get_session)]) -> GroceryService:
    prices = SqlPriceRepo(session)
    return GroceryService(
        SqlGroceryRepo(session),
        SqlRecipeRepo(session),
        SqlPantryRepo(session),
        SqlProfileRepo(session),
        prices,
    )


UserId = Annotated[str, Depends(current_user)]
Service = Annotated[GroceryService, Depends(get_grocery_service)]

# GroceryError code -> (status, API error code, message). The message is shown to the user.
_REFUSALS: dict[str, tuple[int, str, str]] = {
    GroceryError.NOT_FOUND: (404, "not_found", "Plan not found"),
    GroceryError.NOT_READY: (
        409,
        "plan_not_ready",
        "The grocery list is available once the plan is ready.",
    ),
    GroceryError.RECIPE_MISSING: (
        409,
        "recipe_missing",
        "A dinner in this plan uses a recipe that no longer exists. Regenerate the plan.",
    ),
}


def _refusal(exc: GroceryError) -> ApiError:
    status, code, message = _REFUSALS[exc.code]
    return ApiError(status, code, message)


def _uid(user_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(user_id)
    except ValueError:
        raise ApiError(401, "unauthorized", "Invalid token subject") from None


@router.get("/plans/{plan_id}/grocery-list", operation_id="getGroceryList")
async def get_grocery_list(plan_id: uuid.UUID, user_id: UserId, service: Service) -> GroceryListOut:
    """The plan's list grouped by aisle with subtotals. It is built from the plan on the first
    request; later requests return the saved list (use the rebuild endpoint after the plan
    changes). Items are priced from overrides, cached prices and the seed; none from a model."""
    try:
        stored = await service.ensure(_uid(user_id), plan_id)
    except GroceryError as exc:
        raise _refusal(exc) from None
    return list_out(stored, service.now())


@router.post("/plans/{plan_id}/grocery-list/rebuild", operation_id="rebuildGroceryList")
async def rebuild_grocery_list(
    plan_id: uuid.UUID, user_id: UserId, service: Service
) -> GroceryListOut:
    """Rebuild the list from the plan's current dinners and pantry. Items that are still on the
    list stay checked; share settings are kept."""
    try:
        stored = await service.rebuild(_uid(user_id), plan_id)
    except GroceryError as exc:
        raise _refusal(exc) from None
    return list_out(stored, service.now())


@router.patch("/grocery-items/{item_id}", operation_id="updateGroceryItem")
async def update_grocery_item(
    item_id: uuid.UUID, body: GroceryItemPatch, user_id: UserId, service: Service
) -> GroceryItemOut:
    """Check or uncheck an item of your own list."""
    item = await service.set_checked(_uid(user_id), item_id, body.checked)
    if item is None:
        raise ApiError(404, "not_found", "Grocery item not found")
    return item_out(item)


_EXPORTS = {
    "text": ("text/plain; charset=utf-8", "grocery-list.txt"),
    "csv": ("text/csv; charset=utf-8", "grocery-list.csv"),
}


@router.get(
    "/plans/{plan_id}/grocery-list/export",
    operation_id="exportGroceryList",
    response_class=Response,
    responses={
        200: {
            "description": "The list as plain text or CSV.",
            "content": {
                "text/plain": {"schema": {"type": "string"}},
                "text/csv": {"schema": {"type": "string"}},
            },
        }
    },
)
async def export_grocery_list(
    plan_id: uuid.UUID,
    user_id: UserId,
    service: Service,
    fmt: Annotated[Literal["text", "csv"], Query(alias="format")] = "text",
) -> Response:
    """Download the list (built first if needed) as plain text or CSV."""
    try:
        stored = await service.ensure(_uid(user_id), plan_id)
    except GroceryError as exc:
        raise _refusal(exc) from None
    media_type, filename = _EXPORTS[fmt]
    body = to_csv(stored) if fmt == "csv" else to_text(stored)
    return Response(
        content=body.encode("utf-8"),
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post(
    "/plans/{plan_id}/grocery-list/share",
    operation_id="createGroceryShare",
    status_code=201,
    responses={200: {"model": GroceryShareOut, "description": "A live link already exists."}},
)
async def create_grocery_share(
    plan_id: uuid.UUID, user_id: UserId, service: Service, response: Response
) -> GroceryShareOut:
    """Make a read-only link to the list (built first if needed). It expires after 7 days.
    Asking again while a link is live returns that link with 200."""
    try:
        link = await service.create_share(_uid(user_id), plan_id)
    except GroceryError as exc:
        raise _refusal(exc) from None
    if not link.created:
        response.status_code = 200
    log.info("grocery_share_created" if link.created else "grocery_share_reused")
    return share_out(link.token, link.expires_at)


@router.delete(
    "/plans/{plan_id}/grocery-list/share", operation_id="revokeGroceryShare", status_code=204
)
async def revoke_grocery_share(plan_id: uuid.UUID, user_id: UserId, service: Service) -> Response:
    """Revoke the link. It stops working at once. Revoking a list that is not shared is fine."""
    if not await service.revoke_share(_uid(user_id), plan_id):
        raise ApiError(404, "not_found", "Grocery list not found")
    log.info("grocery_share_revoked")
    return Response(status_code=204)


@router.get("/share/{token}", operation_id="getSharedGroceryList", tags=["share"])
async def get_shared_grocery_list(
    token: str, service: Service, response: Response
) -> SharedGroceryListOut:
    """The public, read-only list behind a share link. No sign-in. 404 for any token that is
    unknown, revoked or expired."""
    stored = await service.shared(token)
    if stored is None:
        raise ApiError(404, "not_found", "This link is not available")
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return shared_out(stored)
