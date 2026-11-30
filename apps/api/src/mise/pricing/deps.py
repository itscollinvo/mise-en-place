"""FastAPI wiring for the price service."""

import uuid
from functools import lru_cache
from typing import Annotated

from fastapi import Depends

from mise.auth import current_user
from mise.db.prices import PriceRepo, get_price_repo
from mise.errors import ApiError
from mise.llm.client import LLMClient
from mise.pricing.llm_provider import LLMPriceProvider
from mise.pricing.provider import PriceProvider
from mise.pricing.service import PriceService


@lru_cache
def get_llm_client() -> LLMClient:
    """One client per process: its semaphore serializes model calls."""
    return LLMClient()


def get_price_provider(
    user_id: Annotated[str, Depends(current_user)],
    client: Annotated[LLMClient, Depends(get_llm_client)],
) -> PriceProvider:
    try:
        uid = uuid.UUID(user_id)
    except ValueError:
        raise ApiError(401, "unauthorized", "Invalid token subject") from None
    return LLMPriceProvider(client, uid)


def get_price_service(
    repo: Annotated[PriceRepo, Depends(get_price_repo)],
    provider: Annotated[PriceProvider, Depends(get_price_provider)],
) -> PriceService:
    return PriceService(repo, provider)
