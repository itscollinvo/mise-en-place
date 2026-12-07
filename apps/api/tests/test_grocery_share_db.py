"""Real-Postgres tests for checking items off, exports of a stored list and the share link
(JYR-37): ownership, check/uncheck, share create/read/revoke/expiry, and what a token can reach.

Skipped unless DATABASE_URL points at a database with supabase/migrations and supabase/seed.sql
applied. No model is involved.
"""

import asyncio
import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from mise.db.grocery import SqlGroceryRepo
from mise.db.pantry import SqlPantryRepo
from mise.db.prices import SqlPriceRepo
from mise.db.profiles import SqlProfileRepo
from mise.db.recipes import SqlRecipeRepo
from mise.grocery.export import to_csv, to_text
from mise.grocery.service import GroceryError, GroceryService
from mise.grocery.share import SHARE_TTL, new_share_token
from mise.schemas.grocery import shared_out
from test_grocery_db import Maker, _ingredient, _plan, _recipe, _run

pytestmark = [
    pytest.mark.db,
    pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="DATABASE_URL not set"),
]


def _service(s: AsyncSession, clock: datetime | None = None) -> GroceryService:
    return GroceryService(
        SqlGroceryRepo(s),
        SqlRecipeRepo(s),
        SqlPantryRepo(s),
        SqlProfileRepo(s),
        SqlPriceRepo(s),
        clock=(lambda: clock) if clock else (lambda: datetime.now(UTC)),
    )


async def _list(maker: Maker, user: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID]:
    """A ready plan with two dinners and its built list: (plan id, list id)."""
    async with maker() as s:
        rice, r_size, r_unit, _ = await _ingredient(s, "white rice")
        chicken, c_size, c_unit, _ = await _ingredient(s, "chicken breast")
        a = await _recipe(s, user, "A", [(rice, r_size, r_unit), (chicken, c_size, c_unit)])
        b = await _recipe(s, user, "B", [(chicken, c_size, c_unit)])
        plan_id, _ = await _plan(s, user, [a, b])
        await s.commit()
    async with maker() as s:
        stored = await _service(s).ensure(user, plan_id)
        await s.commit()
    return plan_id, stored.id


def test_check_and_uncheck_belong_to_the_owner() -> None:
    async def body(maker: Maker, user: uuid.UUID, other: uuid.UUID) -> None:
        plan_id, _ = await _list(maker, user)
        async with maker() as s:
            item = (await _service(s).get(user, plan_id) or pytest.fail("no list")).items[0]
            assert item.checked is False

            # Someone else's attempt, and an unknown id, change nothing and look the same.
            assert await _service(s).set_checked(other, item.id, True) is None
            assert await _service(s).set_checked(user, uuid.uuid4(), True) is None
            await s.commit()
        async with maker() as s:
            stored = await _service(s).get(user, plan_id)
            assert stored is not None and not any(i.checked for i in stored.items)

            done = await _service(s).set_checked(user, item.id, True)
            await s.commit()
            assert done is not None and done.checked is True and done.id == item.id
        async with maker() as s:
            stored = await _service(s).get(user, plan_id)
            assert stored is not None
            assert [i.checked for i in stored.items] == [i.id == item.id for i in stored.items]
            undone = await _service(s).set_checked(user, item.id, False)
            await s.commit()
            assert undone is not None and undone.checked is False
        async with maker() as s:
            stored = await _service(s).get(user, plan_id)
            assert stored is not None and not any(i.checked for i in stored.items)

    _run(body)


def test_share_create_read_revoke_and_what_the_link_shows() -> None:
    async def body(maker: Maker, user: uuid.UUID, other: uuid.UUID) -> None:
        plan_id, list_id = await _list(maker, user)
        async with maker() as s:
            link = await _service(s).create_share(user, plan_id)
            await s.commit()
        assert link.created is True and len(link.token) == 43
        assert abs(link.expires_at - (datetime.now(UTC) + SHARE_TTL)) < timedelta(minutes=1)

        async with maker() as s:
            # Asking again returns the live link; nothing is rotated.
            again = await _service(s).create_share(user, plan_id)
            assert (again.token, again.expires_at, again.created) == (
                link.token,
                link.expires_at,
                False,
            )
            await s.commit()

            shared = await _service(s).shared(link.token)
            assert shared is not None and shared.id == list_id
            assert [i.display_name for i in shared.items] == [
                i.display_name
                for i in (await _service(s).get(user, plan_id) or pytest.fail()).items
            ]
            # The public shape carries nothing that identifies the owner, the plan or the rows.
            dumped = str(shared_out(shared).model_dump(mode="json"))
            for private in (str(user), str(plan_id), str(list_id), link.token):
                assert private not in dumped
            for item in shared.items:
                assert str(item.id) not in dumped

            # Unknown and malformed tokens find nothing.
            assert await _service(s).shared(new_share_token()) is None
            assert await _service(s).shared("x") is None

            # Another user can neither share nor revoke it, and cannot see the token.
            with pytest.raises(GroceryError) as err:
                await _service(s).create_share(other, plan_id)
            assert err.value.code == GroceryError.NOT_FOUND
            assert await _service(s).revoke_share(other, plan_id) is False
            assert await _service(s).get(other, plan_id) is None
        async with maker() as s:
            assert await _service(s).shared(link.token) is not None  # still live

            assert await _service(s).revoke_share(user, plan_id) is True
            await s.commit()
        async with maker() as s:
            assert await _service(s).shared(link.token) is None  # at once
            row = (
                await s.execute(
                    text("select share_token, share_expires_at from grocery_lists where id = :l"),
                    {"l": list_id},
                )
            ).one()
            assert row.share_token is None and row.share_expires_at is None
            assert await _service(s).revoke_share(user, plan_id) is True  # nothing to revoke: fine
            fresh = await _service(s).create_share(user, plan_id)
            await s.commit()
        assert fresh.created is True and fresh.token != link.token
        async with maker() as s:
            assert await _service(s).shared(link.token) is None
            assert await _service(s).shared(fresh.token) is not None

    _run(body)


def test_expiry_stops_access_and_a_new_link_replaces_the_old() -> None:
    async def body(maker: Maker, user: uuid.UUID, other: uuid.UUID) -> None:
        plan_id, _ = await _list(maker, user)
        now = datetime.now(UTC)
        async with maker() as s:
            link = await _service(s, now).create_share(user, plan_id)
            await s.commit()
        assert link.expires_at == now + SHARE_TTL
        async with maker() as s:
            just_before = now + SHARE_TTL - timedelta(seconds=1)
            assert await _service(s, just_before).shared(link.token) is not None
            assert (
                await _service(s, now + SHARE_TTL).shared(link.token) is None
            )  # expires_at is out
            later = now + SHARE_TTL + timedelta(days=1)
            fresh = await _service(s, later).create_share(user, plan_id)
            await s.commit()
        assert fresh.created is True and fresh.token != link.token
        assert fresh.expires_at == later + SHARE_TTL
        async with maker() as s:
            assert await _service(s, later).shared(link.token) is None
            assert await _service(s, later).shared(fresh.token) is not None

    _run(body)


def test_two_requests_at_once_settle_on_one_link() -> None:
    async def body(maker: Maker, user: uuid.UUID, other: uuid.UUID) -> None:
        plan_id, _ = await _list(maker, user)

        async def create() -> tuple[str, bool]:
            async with maker() as s:
                link = await _service(s).create_share(user, plan_id)
                await s.commit()
                return link.token, link.created

        results = await asyncio.gather(*(create() for _ in range(5)))
        assert len({token for token, _ in results}) == 1
        assert sum(created for _, created in results) == 1
        async with maker() as s:
            assert await _service(s).shared(results[0][0]) is not None

    _run(body)


def test_a_rebuild_keeps_the_link_and_the_checks() -> None:
    async def body(maker: Maker, user: uuid.UUID, other: uuid.UUID) -> None:
        plan_id, _ = await _list(maker, user)
        async with maker() as s:
            item = (await _service(s).get(user, plan_id) or pytest.fail("no list")).items[0]
            await _service(s).set_checked(user, item.id, True)
            link = await _service(s).create_share(user, plan_id)
            await s.commit()
        async with maker() as s:
            rebuilt = await _service(s).rebuild(user, plan_id)
            await s.commit()
        assert rebuilt.share_token == link.token
        assert [i.checked for i in rebuilt.items if i.id == item.id] == [True]
        async with maker() as s:
            assert await _service(s).shared(link.token) is not None

    _run(body)


def test_a_token_that_is_not_ours_is_never_served_and_tokens_are_unique() -> None:
    async def body(maker: Maker, user: uuid.UUID, other: uuid.UUID) -> None:
        plan_id, list_id = await _list(maker, user)
        other_plan, other_list = await _list(maker, other)
        future = datetime.now(UTC) + timedelta(days=1)
        async with maker() as s:
            await s.execute(
                text(
                    "update grocery_lists set share_token = 'guessable', "
                    "share_expires_at = :e where id = :l"
                ),
                {"e": future, "l": list_id},
            )
            await s.commit()
        async with maker() as s:
            assert await _service(s).shared("guessable") is None  # wrong shape: not looked up
        async with maker() as s:
            with pytest.raises(IntegrityError):
                await s.execute(
                    text("update grocery_lists set share_token = 'guessable' where id = :l"),
                    {"l": other_list},
                )
            await s.rollback()

    _run(body)


def test_an_exported_stored_list_guards_formulas_and_has_every_item() -> None:
    async def body(maker: Maker, user: uuid.UUID, other: uuid.UUID) -> None:
        plan_id, list_id = await _list(maker, user)
        async with maker() as s:
            await s.execute(
                text(
                    'update grocery_items set display_name = \'=HYPERLINK("http://x","y")\' '
                    "where list_id = :l and display_name = 'white rice'"
                ),
                {"l": list_id},
            )
            await s.commit()
        async with maker() as s:
            stored = await _service(s).get(user, plan_id)
            assert stored is not None
            csv_text, plain = to_csv(stored), to_text(stored)
        assert "'=HYPERLINK" in csv_text and ",=HYPERLINK" not in csv_text
        assert "\r\n=" not in csv_text
        assert all(i.display_name in csv_text.replace('""', '"') for i in stored.items)
        assert plain.startswith("Grocery list\nEstimated total: $")
        assert "chicken breast" in plain and "chicken breast" in csv_text

    _run(body)
