"""Pantry persistence. The API uses the service role (RLS does not apply), so every query
filters on the caller's user_id; an item that is not the caller's looks like a missing one."""

import uuid
from typing import Annotated, Any, Protocol

from fastapi import Depends
from sqlalchemy import delete, func, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from mise.db.models import Ingredient, PantryItem
from mise.db.session import get_session
from mise.schemas.pantry import PantryItemIn, PantryItemOut, PantryItemPatch


class UnknownIngredient(Exception):
    """The ingredient id is not in the catalog."""


class DuplicatePantryItem(Exception):
    """The caller already has this ingredient in the pantry."""


class PantryRepo(Protocol):
    async def list_page(
        self, user_id: uuid.UUID, limit: int, after: tuple[str, uuid.UUID] | None
    ) -> list[PantryItemOut]:
        """Up to `limit` items ordered by (name, id), strictly after the keyset `after`."""
        ...

    async def create(self, user_id: uuid.UUID, data: PantryItemIn) -> PantryItemOut:
        """Raises UnknownIngredient or DuplicatePantryItem."""
        ...

    async def update(
        self, user_id: uuid.UUID, item_id: uuid.UUID, data: PantryItemPatch
    ) -> PantryItemOut | None: ...

    async def delete(self, user_id: uuid.UUID, item_id: uuid.UUID) -> bool: ...


_COLUMNS = (
    PantryItem.id,
    PantryItem.ingredient_id,
    Ingredient.name,
    Ingredient.is_staple,
    PantryItem.qty,
    PantryItem.unit,
    PantryItem.updated_at,
)


def _out(row: Any) -> PantryItemOut:
    return PantryItemOut(
        id=row.id,
        ingredient_id=row.ingredient_id,
        name=row.name,
        is_staple=row.is_staple,
        quantity=row.qty,
        unit=row.unit,
        updated_at=row.updated_at,
    )


class SqlPantryRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _get(self, user_id: uuid.UUID, item_id: uuid.UUID) -> PantryItemOut | None:
        row = (
            await self._session.execute(
                select(*_COLUMNS)
                .join(Ingredient, Ingredient.id == PantryItem.ingredient_id)
                .where(PantryItem.user_id == user_id, PantryItem.id == item_id)
            )
        ).first()
        return _out(row) if row else None

    async def list_page(
        self, user_id: uuid.UUID, limit: int, after: tuple[str, uuid.UUID] | None
    ) -> list[PantryItemOut]:
        stmt = (
            select(*_COLUMNS)
            .join(Ingredient, Ingredient.id == PantryItem.ingredient_id)
            .where(PantryItem.user_id == user_id)
            .order_by(Ingredient.name, PantryItem.id)
            .limit(limit)
        )
        if after is not None:
            stmt = stmt.where(tuple_(Ingredient.name, PantryItem.id) > tuple_(*after))
        return [_out(r) for r in (await self._session.execute(stmt)).all()]

    async def create(self, user_id: uuid.UUID, data: PantryItemIn) -> PantryItemOut:
        exists = await self._session.scalar(
            select(Ingredient.id).where(Ingredient.id == data.ingredient_id)
        )
        if exists is None:
            raise UnknownIngredient
        item_id = await self._session.scalar(
            insert(PantryItem)
            .values(
                user_id=user_id,
                ingredient_id=data.ingredient_id,
                qty=data.quantity,
                unit=data.unit,
            )
            .on_conflict_do_nothing(index_elements=["user_id", "ingredient_id"])
            .returning(PantryItem.id)
        )
        if item_id is None:
            raise DuplicatePantryItem
        item = await self._get(user_id, item_id)
        assert item is not None
        return item

    async def update(
        self, user_id: uuid.UUID, item_id: uuid.UUID, data: PantryItemPatch
    ) -> PantryItemOut | None:
        values: dict[str, Any] = {}
        if "quantity" in data.model_fields_set:
            values["qty"] = data.quantity
        if "unit" in data.model_fields_set:
            values["unit"] = data.unit
        if values:
            updated = await self._session.scalar(
                update(PantryItem)
                .where(PantryItem.user_id == user_id, PantryItem.id == item_id)
                .values(**values, updated_at=func.now())
                .returning(PantryItem.id)
            )
            if updated is None:
                return None
        return await self._get(user_id, item_id)

    async def delete(self, user_id: uuid.UUID, item_id: uuid.UUID) -> bool:
        deleted = await self._session.scalar(
            delete(PantryItem)
            .where(PantryItem.user_id == user_id, PantryItem.id == item_id)
            .returning(PantryItem.id)
        )
        return deleted is not None


def get_pantry_repo(session: Annotated[AsyncSession, Depends(get_session)]) -> PantryRepo:
    return SqlPantryRepo(session)
