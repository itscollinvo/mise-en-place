"""Grocery list request and response schemas (SSD 3.2, 7). Money is integer cents.

The owner's list (`GroceryListOut`) carries ids, check state and the share link. The public view
(`SharedGroceryListOut`) is deliberately smaller: it is what anyone holding a link sees, so it has
no ids of any kind, no check state, no pantry items and no dates other than the link's expiry.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, PlainSerializer

from mise.db.grocery import StoredItem, StoredList
from mise.grocery.aisles import AisleGroup, aisle_label, group_by_aisle

# JSON numbers on the wire; Decimal stays the in-process type (as in the pantry schemas).
Qty = Annotated[Decimal, PlainSerializer(float, return_type=float, when_used="json")]


class GroceryItemPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    checked: bool


class GroceryItemOut(BaseModel):
    id: uuid.UUID
    name: str
    qty: Qty | None
    unit: str | None
    needed_qty: Qty | None
    est_cost_cents: int | None  # None: not priced. 0: nothing to buy
    category: str | None
    in_pantry: bool
    checked: bool
    used_by: list[uuid.UUID]  # the plan's dinners (plan_meals ids) that need it


class GroceryAisleOut(BaseModel):
    category: str
    label: str
    subtotal_cents: int  # unpriced items count as 0
    items: list[GroceryItemOut]


class GroceryShareOut(BaseModel):
    token: str
    path: str  # the web route to open, e.g. /share/<token>; the web app adds its own origin
    expires_at: datetime


class GroceryListOut(BaseModel):
    id: uuid.UUID
    plan_id: uuid.UUID
    total_est_cents: int | None  # includes the staples allowance
    staples_allowance_cents: int | None  # total minus the items' prices
    unpriced_count: int  # items still to buy that have no price
    created_at: datetime
    aisles: list[GroceryAisleOut]
    share: GroceryShareOut | None  # the live share link, if any


class SharedItemOut(BaseModel):
    name: str
    qty: Qty | None
    unit: str | None
    est_cost_cents: int | None


class SharedAisleOut(BaseModel):
    category: str
    label: str
    subtotal_cents: int
    items: list[SharedItemOut]


class SharedGroceryListOut(BaseModel):
    total_est_cents: int | None
    expires_at: datetime
    aisles: list[SharedAisleOut]


def share_out(token: str, expires_at: datetime) -> GroceryShareOut:
    return GroceryShareOut(token=token, path=f"/share/{token}", expires_at=expires_at)


def item_out(item: StoredItem) -> GroceryItemOut:
    return GroceryItemOut(
        id=item.id,
        name=item.display_name,
        qty=item.qty,
        unit=item.unit,
        needed_qty=item.needed_qty,
        est_cost_cents=item.est_cost_cents,
        category=item.category,
        in_pantry=item.in_pantry,
        checked=item.checked,
        used_by=list(item.used_by),
    )


def _aisle_out(group: AisleGroup[StoredItem]) -> GroceryAisleOut:
    return GroceryAisleOut(
        category=group.category,
        label=aisle_label(group.category),
        subtotal_cents=group.subtotal_cents,
        items=[item_out(i) for i in group.items],
    )


def list_out(stored: StoredList, now: datetime) -> GroceryListOut:
    priced = sum(i.est_cost_cents or 0 for i in stored.items)
    share = None
    if (
        stored.share_token is not None
        and stored.share_expires_at is not None
        and stored.share_expires_at > now
    ):
        share = share_out(stored.share_token, stored.share_expires_at)
    return GroceryListOut(
        id=stored.id,
        plan_id=stored.plan_id,
        total_est_cents=stored.total_est_cents,
        staples_allowance_cents=(
            None if stored.total_est_cents is None else max(stored.total_est_cents - priced, 0)
        ),
        unpriced_count=sum(1 for i in stored.items if i.est_cost_cents is None),
        created_at=stored.created_at,
        aisles=[_aisle_out(g) for g in group_by_aisle(stored.items)],
        share=share,
    )


def shared_out(stored: StoredList) -> SharedGroceryListOut:
    """The public view. Items already covered by the pantry are left out: they are not to be
    bought, and what the owner keeps in their pantry is theirs."""
    assert stored.share_expires_at is not None
    to_buy = [i for i in stored.items if not i.in_pantry]
    return SharedGroceryListOut(
        total_est_cents=stored.total_est_cents,
        expires_at=stored.share_expires_at,
        aisles=[
            SharedAisleOut(
                category=g.category,
                label=aisle_label(g.category),
                subtotal_cents=g.subtotal_cents,
                items=[
                    SharedItemOut(
                        name=i.display_name, qty=i.qty, unit=i.unit, est_cost_cents=i.est_cost_cents
                    )
                    for i in g.items
                ],
            )
            for g in group_by_aisle(to_buy)
        ],
    )
