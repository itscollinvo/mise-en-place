"""Price endpoints. The caller id comes from the verified JWT; overrides are scoped to it."""

import uuid
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from mise.auth import current_user
from mise.errors import ApiError
from mise.pricing.deps import get_price_service
from mise.pricing.service import PriceService, UnknownIngredientError
from mise.schemas.prices import PriceOverrideIn, PriceOverrideOut, PriceQuoteOut, PricesOut

router = APIRouter(prefix="/v1", tags=["prices"])

MAX_INGREDIENT_IDS = 60

UserId = Annotated[str, Depends(current_user)]
Service = Annotated[PriceService, Depends(get_price_service)]


def _uid(user_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(user_id)
    except ValueError:
        raise ApiError(401, "unauthorized", "Invalid token subject") from None


@router.get("/prices", operation_id="getPrices")
async def get_prices(
    user_id: UserId,
    service: Service,
    zip: Annotated[str, Query(pattern=r"^\d{5}$")],
    ingredient_ids: Annotated[list[uuid.UUID], Query(min_length=1, max_length=MAX_INGREDIENT_IDS)],
) -> PricesOut:
    zip3 = zip[:3]
    try:
        quotes = await service.quote(_uid(user_id), ingredient_ids, zip3)
    except UnknownIngredientError:
        raise ApiError(404, "not_found", "Unknown ingredient id") from None
    return PricesOut(
        zip3=zip3,
        quotes=[
            PriceQuoteOut(**{**q.model_dump(), "package_size": float(q.package_size)})
            for q in quotes
        ],
    )


@router.put("/prices/overrides/{ingredient_id}", operation_id="putPriceOverride")
async def put_price_override(
    ingredient_id: uuid.UUID, body: PriceOverrideIn, user_id: UserId, service: Service
) -> PriceOverrideOut:
    size = Decimal(str(body.package_size)) if body.package_size is not None else None
    try:
        row = await service.set_override(
            _uid(user_id),
            ingredient_id,
            body.package_price_cents,
            size,
            body.package_unit,
            body.store_label,
        )
    except UnknownIngredientError:
        raise ApiError(404, "not_found", "Ingredient not found") from None
    return PriceOverrideOut(
        ingredient_id=row.ingredient_id,
        package_price_cents=row.package_price_cents,
        package_size=float(row.package_size) if row.package_size is not None else None,
        package_unit=row.package_unit,
        store_label=row.store_label,
        updated_at=row.updated_at,
    )


@router.delete(
    "/prices/overrides/{ingredient_id}", operation_id="deletePriceOverride", status_code=204
)
async def delete_price_override(
    ingredient_id: uuid.UUID, user_id: UserId, service: Service
) -> Response:
    try:
        await service.delete_override(_uid(user_id), ingredient_id)
    except UnknownIngredientError:
        raise ApiError(404, "not_found", "Ingredient not found") from None
    return Response(status_code=204)
