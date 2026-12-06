"""The grocery service on in-memory repos: plan in, pantry and seeded or cached prices applied."""

import uuid
from datetime import timedelta
from decimal import Decimal

import pytest

from grocery_fakes import (
    CHICKEN,
    MILK,
    NOW,
    OTHER,
    SALT,
    USER,
    FakeGroceryRepo,
    FakeRecipeRepo,
    line,
    recipe,
)
from mise.db.grocery import PlanMealRef
from mise.db.prices import EstimateRow
from mise.grocery.service import GroceryError, GroceryService
from mise.pricing.packages import STAPLES_ALLOWANCE_CENTS
from mise.schemas.pantry import PantryItemIn
from mise.schemas.profile import ProfileIn
from pantry_fakes import FakePantryRepo
from plan_fakes import FakeProfileRepo
from price_fakes import FakePriceRepo, ing

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


R0 = recipe(0, [line(CHICKEN, "2", "lb"), line(MILK, "1", "cup"), line(SALT, "1", "tsp")])
R1 = recipe(1, [line(CHICKEN, "1", "lb"), line(MILK, "1", "pint")])


class Rig:
    def __init__(self, zip_code: str | None = "10001") -> None:
        self.grocery = FakeGroceryRepo()
        self.prices = FakePriceRepo(
            [
                ing(10, "chicken breast", package_size=Decimal(3), package_unit="lb"),
                ing(11, "milk", package_size=Decimal(1), package_unit="gal"),
                ing(12, "salt", package_size=Decimal(26), package_unit="oz", is_staple=True),
            ]
        )
        self.pantry = FakePantryRepo(
            {CHICKEN: ("chicken breast", False), MILK: ("milk", False), SALT: ("salt", True)}
        )
        self.profiles = FakeProfileRepo(ProfileIn(zip=zip_code))
        self.recipes = FakeRecipeRepo([R0, R1])
        self.service = GroceryService(
            self.grocery,
            self.recipes,
            self.pantry,
            self.profiles,
            self.prices,
            clock=lambda: NOW,
        )

    def seed(self, region: str = "000", **cents: int) -> None:
        for iid, price in ((CHICKEN, cents.get("chicken")), (MILK, cents.get("milk"))):
            if price is not None:
                unit = "lb" if iid == CHICKEN else "gal"
                self.prices.estimates.append(EstimateRow(iid, region, unit, price, 0.4, None))

    def plan(self, owner: uuid.UUID = USER, status: str = "ready") -> uuid.UUID:
        meals = [
            PlanMealRef(uuid.UUID(int=7000), 0, R0.id, 2),
            PlanMealRef(uuid.UUID(int=7001), 3, R1.id, 4),
        ]
        return self.grocery.add_plan(owner, meals, status)


async def test_builds_and_saves_the_list_from_seeded_prices() -> None:
    rig = Rig()
    rig.seed(chicken=1299, milk=399)
    plan_id = rig.plan()
    stored = await rig.service.rebuild(USER, plan_id)

    by_name = {i.display_name: i for i in stored.items}
    # chicken: 2 lb + 1 lb scaled to 4 servings (2 lb) = 4 lb: two 3 lb packs
    assert (by_name["chicken breast"].qty, by_name["chicken breast"].est_cost_cents) == (
        Decimal(6),
        2598,
    )
    # milk: 1 cup + 1 pint at 4 servings (2 pints) = 0.0625 + 0.25 gal: one gallon
    assert by_name["milk"].est_cost_cents == 399
    assert by_name["salt"].in_pantry is True
    assert stored.total_est_cents == 2598 + 399 + STAPLES_ALLOWANCE_CENTS
    assert by_name["chicken breast"].used_by == (uuid.UUID(int=7000), uuid.UUID(int=7001))
    assert await rig.service.get(USER, plan_id) == stored
    assert await rig.service.get(OTHER, plan_id) is None


async def test_the_regional_cache_beats_the_national_seed() -> None:
    rig = Rig("10001")
    rig.seed("000", chicken=1299, milk=399)
    rig.seed("100", chicken=1499)
    stored = await rig.service.rebuild(USER, rig.plan())
    by_name = {i.display_name: i for i in stored.items}
    assert by_name["chicken breast"].est_cost_cents == 2 * 1499
    assert by_name["milk"].est_cost_cents == 399


async def test_an_expired_cache_row_is_not_used() -> None:
    rig = Rig("10001")
    rig.seed("000", chicken=1299, milk=399)
    rig.prices.estimates.append(
        EstimateRow(CHICKEN, "100", "lb", 1, 0.4, NOW - timedelta(seconds=1))
    )
    stored = await rig.service.rebuild(USER, rig.plan())
    assert {i.display_name: i for i in stored.items}["chicken breast"].est_cost_cents == 2598


async def test_a_user_price_override_wins() -> None:
    rig = Rig()
    rig.seed(chicken=1299, milk=399)
    await rig.prices.set_override(USER, MILK, 250, Decimal("0.5"), "gal", None)
    stored = await rig.service.rebuild(USER, rig.plan())
    milk = {i.display_name: i for i in stored.items}["milk"]
    assert (milk.qty, milk.est_cost_cents) == (Decimal("0.5"), 250)  # 0.3125 gal: one half-gallon


async def test_unpriced_ingredients_are_listed_and_nothing_is_asked_or_cached() -> None:
    rig = Rig()  # no seed rows at all
    stored = await rig.service.rebuild(USER, rig.plan())
    by_name = {i.display_name: i for i in stored.items}
    assert by_name["chicken breast"].est_cost_cents is None
    assert by_name["chicken breast"].needed_qty == Decimal(4)
    assert stored.total_est_cents == STAPLES_ALLOWANCE_CENTS
    assert rig.prices.saved == []  # no provider, so no estimate was written back


async def test_no_zip_falls_back_to_the_national_seed() -> None:
    rig = Rig(zip_code=None)
    rig.seed("000", chicken=1299)
    stored = await rig.service.rebuild(USER, rig.plan())
    assert {i.display_name: i for i in stored.items}["chicken breast"].est_cost_cents == 2598


async def test_the_pantry_is_subtracted() -> None:
    rig = Rig()
    rig.seed(chicken=1299, milk=399)
    await rig.pantry.create(
        USER, PantryItemIn(ingredient_id=CHICKEN, quantity=Decimal(2), unit="lb")
    )
    await rig.pantry.create(USER, PantryItemIn(ingredient_id=MILK))  # have some
    stored = await rig.service.rebuild(USER, rig.plan())
    by_name = {i.display_name: i for i in stored.items}
    assert (by_name["chicken breast"].qty, by_name["chicken breast"].est_cost_cents) == (
        Decimal(3),
        1299,
    )
    assert by_name["chicken breast"].needed_qty == Decimal(4)
    assert (by_name["milk"].in_pantry, by_name["milk"].est_cost_cents) == (True, 0)
    assert stored.total_est_cents == 1299 + STAPLES_ALLOWANCE_CENTS


async def test_another_users_pantry_is_not_used() -> None:
    rig = Rig()
    rig.seed(chicken=1299, milk=399)
    await rig.pantry.create(OTHER, PantryItemIn(ingredient_id=CHICKEN))
    stored = await rig.service.rebuild(USER, rig.plan())
    assert {i.display_name: i for i in stored.items}["chicken breast"].in_pantry is False


async def test_a_rebuild_keeps_checked_items_and_ids_and_drops_removed_ones() -> None:
    rig = Rig()
    rig.seed(chicken=1299, milk=399)
    plan_id = rig.plan()
    first = await rig.service.rebuild(USER, plan_id)
    rig.grocery.check(USER, plan_id, "chicken breast")
    ids = {i.display_name: i.id for i in first.items}

    # The week changes: the second dinner is gone, so the milk shrinks and the chicken too.
    rig.grocery.plans[USER, plan_id] = rig.grocery.plans[USER, plan_id].__class__(
        plan_id, "ready", rig.grocery.plans[USER, plan_id].meals[:1]
    )
    second = await rig.service.rebuild(USER, plan_id)
    by_name = {i.display_name: i for i in second.items}
    assert second.id == first.id
    assert by_name["chicken breast"].checked is True
    assert by_name["chicken breast"].id == ids["chicken breast"]
    assert by_name["chicken breast"].est_cost_cents == 1299  # 2 lb: one pack
    assert by_name["milk"].checked is False
    assert by_name["chicken breast"].used_by == (uuid.UUID(int=7000),)


@pytest.mark.parametrize(
    ("owner", "status", "code"),
    [
        (OTHER, "ready", GroceryError.NOT_FOUND),
        (USER, "draft", GroceryError.NOT_READY),
        (USER, "generating", GroceryError.NOT_READY),
        (USER, "infeasible", GroceryError.NOT_READY),
        (USER, "archived", GroceryError.NOT_READY),
    ],
)
async def test_refuses_plans_that_are_not_the_callers_or_not_ready(
    owner: uuid.UUID, status: str, code: str
) -> None:
    rig = Rig()
    plan_id = rig.plan(USER, status)
    with pytest.raises(GroceryError) as err:
        await rig.service.rebuild(owner, plan_id)
    assert err.value.code == code
    assert rig.grocery.saves == 0


async def test_active_plans_are_listable() -> None:
    rig = Rig()
    stored = await rig.service.rebuild(USER, rig.plan(status="active"))
    assert stored.items


async def test_unknown_plan_and_empty_plan_and_missing_recipe() -> None:
    rig = Rig()
    with pytest.raises(GroceryError) as err:
        await rig.service.rebuild(USER, uuid.uuid4())
    assert err.value.code == GroceryError.NOT_FOUND

    empty = rig.grocery.add_plan(USER, [])
    with pytest.raises(GroceryError) as err:
        await rig.service.rebuild(USER, empty)
    assert err.value.code == GroceryError.NOT_READY

    rig.recipes.recipes.pop(R1.id)
    with pytest.raises(GroceryError) as err:
        await rig.service.rebuild(USER, rig.plan())
    assert err.value.code == GroceryError.RECIPE_MISSING
