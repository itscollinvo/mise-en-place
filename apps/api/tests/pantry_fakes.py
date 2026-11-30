"""In-memory fake pantry repo for the router tests (no database, no network)."""

import uuid
from datetime import UTC, datetime, timedelta

from mise.db.pantry import DuplicatePantryItem, UnknownIngredient
from mise.schemas.pantry import PantryItemIn, PantryItemOut, PantryItemPatch

_EPOCH = datetime(2026, 1, 1, tzinfo=UTC)


class FakePantryRepo:
    def __init__(self, catalog: dict[uuid.UUID, tuple[str, bool]]) -> None:
        self.catalog = catalog  # ingredient id -> (name, is_staple)
        self.rows: dict[uuid.UUID, tuple[uuid.UUID, PantryItemOut]] = {}  # id -> (owner, item)
        self._tick = 0

    def _now(self) -> datetime:
        self._tick += 1
        return _EPOCH + timedelta(seconds=self._tick)

    async def list_page(
        self, user_id: uuid.UUID, limit: int, after: tuple[str, uuid.UUID] | None
    ) -> list[PantryItemOut]:
        mine = sorted(
            (item for owner, item in self.rows.values() if owner == user_id),
            key=lambda i: (i.name, i.id),
        )
        if after is not None:
            mine = [i for i in mine if (i.name, i.id) > after]
        return mine[:limit]

    async def create(self, user_id: uuid.UUID, data: PantryItemIn) -> PantryItemOut:
        if data.ingredient_id not in self.catalog:
            raise UnknownIngredient
        if any(
            o == user_id and i.ingredient_id == data.ingredient_id for o, i in self.rows.values()
        ):
            raise DuplicatePantryItem
        name, staple = self.catalog[data.ingredient_id]
        item = PantryItemOut(
            id=uuid.uuid4(),
            ingredient_id=data.ingredient_id,
            name=name,
            is_staple=staple,
            quantity=data.quantity,
            unit=data.unit,
            updated_at=self._now(),
        )
        self.rows[item.id] = (user_id, item)
        return item

    async def update(
        self, user_id: uuid.UUID, item_id: uuid.UUID, data: PantryItemPatch
    ) -> PantryItemOut | None:
        row = self.rows.get(item_id)
        if row is None or row[0] != user_id:
            return None
        changes: dict[str, object] = {"updated_at": self._now()}
        if "quantity" in data.model_fields_set:
            changes["quantity"] = data.quantity
        if "unit" in data.model_fields_set:
            changes["unit"] = data.unit
        item = row[1].model_copy(update=changes)
        self.rows[item_id] = (user_id, item)
        return item

    async def delete(self, user_id: uuid.UUID, item_id: uuid.UUID) -> bool:
        row = self.rows.get(item_id)
        if row is None or row[0] != user_id:
            return False
        del self.rows[item_id]
        return True
