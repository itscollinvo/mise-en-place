"""Grocery list persistence (SSD 3.2 grocery_lists, grocery_items). The API and worker use the
service role (RLS does not apply), so every query filters on the owner's user_id. A plan has at
most one list (grocery_lists.plan_id is unique); saving rebuilds it in place.

Callers commit. There is no ORM model for these tables, so the queries are plain SQL.
"""

import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Protocol

from fastapi import Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from mise.db.session import get_session
from mise.grocery.aisles import aisle_rank
from mise.grocery.builder import CatalogEntry, GroceryList

_QTY_PLACES = Decimal("0.001")  # numeric(10,3)


@dataclass(frozen=True)
class PlanMealRef:
    id: uuid.UUID
    day: int
    recipe_id: uuid.UUID
    servings: int | None


@dataclass(frozen=True)
class PlanForList:
    id: uuid.UUID
    status: str
    meals: tuple[PlanMealRef, ...]


@dataclass(frozen=True)
class StoredItem:
    id: uuid.UUID
    ingredient_id: uuid.UUID | None
    display_name: str
    qty: Decimal | None
    unit: str | None
    needed_qty: Decimal | None
    est_cost_cents: int | None
    category: str | None
    in_pantry: bool
    checked: bool
    used_by: tuple[uuid.UUID, ...]


@dataclass(frozen=True)
class StoredList:
    id: uuid.UUID
    plan_id: uuid.UUID
    total_est_cents: int | None
    created_at: datetime
    items: tuple[StoredItem, ...]  # in aisle order, then by name


class GroceryRepo(Protocol):
    async def load_plan(self, user_id: uuid.UUID, plan_id: uuid.UUID) -> PlanForList | None: ...

    async def catalog(self, ids: Collection[uuid.UUID]) -> dict[uuid.UUID, CatalogEntry]: ...

    async def get_list(self, user_id: uuid.UUID, plan_id: uuid.UUID) -> StoredList | None: ...

    async def save_list(
        self, user_id: uuid.UUID, plan_id: uuid.UUID, built: GroceryList
    ) -> StoredList:
        """Create the plan's list or rebuild it. Items that are still on the list keep their id
        and `checked`; the rest are removed. Share settings are left alone."""
        ...


_Key = tuple[uuid.UUID | None, str, str | None]


def _key(ingredient_id: uuid.UUID | None, display_name: str, unit: str | None) -> _Key:
    return (ingredient_id, display_name.casefold(), unit)


class SqlGroceryRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def load_plan(self, user_id: uuid.UUID, plan_id: uuid.UUID) -> PlanForList | None:
        plan = (
            await self._session.execute(
                text(
                    "select id, status::text as status from meal_plans "
                    "where id = :p and user_id = :u"
                ),
                {"p": plan_id, "u": user_id},
            )
        ).first()
        if plan is None:
            return None
        rows = (
            await self._session.execute(
                text(
                    "select id, day, recipe_id, servings from plan_meals "
                    "where plan_id = :p order by day, slot, id"
                ),
                {"p": plan_id},
            )
        ).all()
        meals = tuple(PlanMealRef(r.id, r.day, r.recipe_id, r.servings) for r in rows)
        return PlanForList(plan.id, plan.status, meals)

    async def catalog(self, ids: Collection[uuid.UUID]) -> dict[uuid.UUID, CatalogEntry]:
        if not ids:
            return {}
        rows = (
            await self._session.execute(
                text(
                    "select id, name, category::text as category, is_staple "
                    "from ingredients where id = any(:ids)"
                ),
                {"ids": list(ids)},
            )
        ).all()
        return {r.id: CatalogEntry(r.id, r.name, r.category, bool(r.is_staple)) for r in rows}

    async def get_list(self, user_id: uuid.UUID, plan_id: uuid.UUID) -> StoredList | None:
        head = (
            await self._session.execute(
                text(
                    "select id, plan_id, total_est_cents, created_at from grocery_lists "
                    "where plan_id = :p and user_id = :u"
                ),
                {"p": plan_id, "u": user_id},
            )
        ).first()
        if head is None:
            return None
        rows = (
            await self._session.execute(
                text(
                    "select id, ingredient_id, display_name, qty, unit, needed_qty, "
                    "est_cost_cents, category::text as category, in_pantry, checked, used_by "
                    "from grocery_items where list_id = :l"
                ),
                {"l": head.id},
            )
        ).all()
        items = sorted(
            (
                StoredItem(
                    id=r.id,
                    ingredient_id=r.ingredient_id,
                    display_name=r.display_name,
                    qty=r.qty,
                    unit=r.unit,
                    needed_qty=r.needed_qty,
                    est_cost_cents=r.est_cost_cents,
                    category=r.category,
                    in_pantry=r.in_pantry,
                    checked=r.checked,
                    used_by=tuple(r.used_by or ()),
                )
                for r in rows
            ),
            key=lambda i: (aisle_rank(i.category), i.display_name.casefold(), i.unit or "", i.id),
        )
        return StoredList(
            head.id, head.plan_id, head.total_est_cents, head.created_at, tuple(items)
        )

    async def save_list(
        self, user_id: uuid.UUID, plan_id: uuid.UUID, built: GroceryList
    ) -> StoredList:
        list_id = (
            await self._session.execute(
                text(
                    """
                    insert into grocery_lists (user_id, plan_id, total_est_cents)
                    values (:u, :p, :total)
                    on conflict (plan_id) do update set total_est_cents = excluded.total_est_cents
                    where grocery_lists.user_id = excluded.user_id
                    returning id
                    """
                ),
                {"u": user_id, "p": plan_id, "total": built.total_est_cents},
            )
        ).scalar_one_or_none()
        if list_id is None:
            raise LookupError("the plan's grocery list belongs to another user")

        old = (
            await self._session.execute(
                text(
                    "select id, ingredient_id, display_name, unit, checked "
                    "from grocery_items where list_id = :l"
                ),
                {"l": list_id},
            )
        ).all()
        previous = {_key(r.ingredient_id, r.display_name, r.unit): r for r in old}
        await self._session.execute(
            text("delete from grocery_items where list_id = :l"), {"l": list_id}
        )

        params = []
        for item in built.items:
            prior = previous.pop(_key(item.ingredient_id, item.display_name, item.unit), None)
            params.append(
                {
                    "id": prior.id if prior else uuid.uuid4(),
                    "l": list_id,
                    "ing": item.ingredient_id,
                    "name": item.display_name,
                    "qty": _q(item.qty),
                    "unit": item.unit,
                    "needed": _q(item.needed_qty),
                    "cost": item.est_cost_cents,
                    "category": item.category,
                    "in_pantry": item.in_pantry,
                    "checked": bool(prior and prior.checked),
                    "used_by": list(item.used_by),
                }
            )
        if params:
            await self._session.execute(
                text(
                    """
                    insert into grocery_items (id, list_id, ingredient_id, display_name, qty, unit,
                        needed_qty, est_cost_cents, category, in_pantry, checked, used_by)
                    values (:id, :l, :ing, :name, :qty, :unit, :needed, :cost,
                        cast(:category as ingredient_category), :in_pantry, :checked,
                        cast(:used_by as uuid[]))
                    """
                ),
                params,
            )
        stored = await self.get_list(user_id, plan_id)
        assert stored is not None
        return stored


def _q(qty: Decimal | None) -> Decimal | None:
    return None if qty is None else qty.quantize(_QTY_PLACES)


def get_grocery_repo(session: Annotated[AsyncSession, Depends(get_session)]) -> GroceryRepo:
    return SqlGroceryRepo(session)
