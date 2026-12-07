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
from typing import Annotated, Any, Protocol

from fastapi import Depends
from sqlalchemy import Row, text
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
    share_token: str | None = None  # secret: only the owner's view and the share lookup carry it
    share_expires_at: datetime | None = None


@dataclass(frozen=True)
class ShareLink:
    token: str
    expires_at: datetime
    created: bool  # False: an unexpired link already existed and was returned as is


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

    async def set_checked(
        self, user_id: uuid.UUID, item_id: uuid.UUID, checked: bool
    ) -> StoredItem | None:
        """Check or uncheck one item of the user's own list. None: no such item for this user."""
        ...

    async def create_share(
        self,
        user_id: uuid.UUID,
        plan_id: uuid.UUID,
        token: str,
        expires_at: datetime,
        now: datetime,
    ) -> ShareLink | None:
        """Share the user's list. A link that has not expired is returned as is; otherwise
        `token` and `expires_at` replace whatever was there. None: the user has no such list."""
        ...

    async def revoke_share(self, user_id: uuid.UUID, plan_id: uuid.UUID) -> bool:
        """Clear the list's share token. False: the user has no such list. Clearing a list that
        is not shared is not an error."""
        ...

    async def get_shared(self, token: str, now: datetime) -> StoredList | None:
        """The list a live (not revoked, not expired) share token points at, by token alone."""
        ...


_HEAD_COLS = "id, plan_id, total_est_cents, created_at, share_token, share_expires_at"
_ITEM_COLS = (
    "id, ingredient_id, display_name, qty, unit, needed_qty, est_cost_cents, "
    "category::text as category, in_pantry, checked, used_by"
)
_ITEM_COLS_RETURNING = (
    "grocery_items.id, grocery_items.ingredient_id, grocery_items.display_name, "
    "grocery_items.qty, grocery_items.unit, grocery_items.needed_qty, "
    "grocery_items.est_cost_cents, grocery_items.category::text as category, "
    "grocery_items.in_pantry, grocery_items.checked, grocery_items.used_by"
)

_Key = tuple[uuid.UUID | None, str, str | None]


def _item(r: Row[Any]) -> StoredItem:
    return StoredItem(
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
                text(f"select {_HEAD_COLS} from grocery_lists where plan_id = :p and user_id = :u"),
                {"p": plan_id, "u": user_id},
            )
        ).first()
        return None if head is None else await self._with_items(head)

    async def get_shared(self, token: str, now: datetime) -> StoredList | None:
        head = (
            await self._session.execute(
                text(
                    f"select {_HEAD_COLS} from grocery_lists "
                    "where share_token = :t and share_expires_at > :now"
                ),
                {"t": token, "now": now},
            )
        ).first()
        return None if head is None else await self._with_items(head)

    async def _with_items(self, head: Row[Any]) -> StoredList:
        rows = (
            await self._session.execute(
                text(f"select {_ITEM_COLS} from grocery_items where list_id = :l"),
                {"l": head.id},
            )
        ).all()
        items = sorted(
            (_item(r) for r in rows),
            key=lambda i: (aisle_rank(i.category), i.display_name.casefold(), i.unit or "", i.id),
        )
        return StoredList(
            head.id,
            head.plan_id,
            head.total_est_cents,
            head.created_at,
            tuple(items),
            head.share_token,
            head.share_expires_at,
        )

    async def set_checked(
        self, user_id: uuid.UUID, item_id: uuid.UUID, checked: bool
    ) -> StoredItem | None:
        row = (
            await self._session.execute(
                text(
                    "update grocery_items set checked = :c from grocery_lists g "
                    "where grocery_items.id = :i and grocery_items.list_id = g.id "
                    f"and g.user_id = :u returning {_ITEM_COLS_RETURNING}"
                ),
                {"c": checked, "i": item_id, "u": user_id},
            )
        ).first()
        return None if row is None else _item(row)

    async def create_share(
        self,
        user_id: uuid.UUID,
        plan_id: uuid.UUID,
        token: str,
        expires_at: datetime,
        now: datetime,
    ) -> ShareLink | None:
        # One statement, so two concurrent requests settle on one token: every SET expression
        # sees the old row.
        row = (
            await self._session.execute(
                text(
                    """
                    update grocery_lists set
                      share_token = case when share_token is not null and share_expires_at > :now
                        then share_token else :t end,
                      share_expires_at = case when share_token is not null
                        and share_expires_at > :now then share_expires_at else :exp end
                    where plan_id = :p and user_id = :u
                    returning share_token, share_expires_at
                    """
                ),
                {"t": token, "exp": expires_at, "now": now, "p": plan_id, "u": user_id},
            )
        ).first()
        if row is None:
            return None
        return ShareLink(row.share_token, row.share_expires_at, row.share_token == token)

    async def revoke_share(self, user_id: uuid.UUID, plan_id: uuid.UUID) -> bool:
        row = (
            await self._session.execute(
                text(
                    "update grocery_lists set share_token = null, share_expires_at = null "
                    "where plan_id = :p and user_id = :u returning id"
                ),
                {"p": plan_id, "u": user_id},
            )
        ).first()
        return row is not None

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
