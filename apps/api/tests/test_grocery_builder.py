"""The grocery list builder: merge, normalize units, subtract the pantry, round to packages."""

import uuid
from decimal import Decimal

import pytest

from grocery_fakes import (
    CATALOG,
    CHICKEN,
    CILANTRO,
    CUMIN,
    EGGS,
    MILK,
    QUOTES,
    RICE,
    SALT,
    held,
    line,
    meal,
    quote,
    recipe,
)
from mise.grocery.aisles import AISLE_ORDER, aisle_of, group_by_aisle
from mise.grocery.builder import GroceryLine, GroceryList, build_grocery_list
from mise.planner.ingredients import recipe_quantities, supplies_for
from mise.pricing.packages import STAPLES_ALLOWANCE_CENTS, normalize_unit, purchase_line
from mise.pricing.provider import IngredientInfo


def build(meals, pantry=None, quotes=QUOTES) -> GroceryList:
    return build_grocery_list(meals, CATALOG, quotes, {p.ingredient_id: p for p in pantry or []})


def only(result: GroceryList, name: str) -> GroceryLine:
    found = [i for i in result.items if i.display_name == name]
    assert len(found) == 1, found
    return found[0]


def chicken_week(*lines: tuple[str, str]) -> list:
    return [meal(d, recipe(d, [line(CHICKEN, q, u)])) for d, (q, u) in enumerate(lines)]


def test_merges_meals_and_converts_units_into_the_package_unit() -> None:
    meals = [
        meal(0, recipe(0, [line(CHICKEN, "12", "oz")])),
        meal(2, recipe(2, [line(CHICKEN, "1", "pounds")])),
        meal(4, recipe(4, [line(CHICKEN, "8", "OZ")]), servings=4),  # scaled 2 -> 4: 16 oz
    ]
    result = build(meals)
    chicken = only(result, "chicken breast")
    assert chicken.needed_qty == Decimal("2.75")  # lb
    assert (chicken.qty, chicken.unit, chicken.packages) == (Decimal(3), "lb", 1)
    assert chicken.leftover_qty == Decimal("0.25")
    assert chicken.est_cost_cents == 1299
    assert chicken.in_pantry is False
    assert chicken.price_source == "seed"
    assert chicken.used_by == tuple(m.id for m in meals)
    assert result.purchases_cents == 1299
    assert result.total_est_cents == 1299 + STAPLES_ALLOWANCE_CENTS


def test_buys_whole_packages() -> None:
    result = build(chicken_week(("3", "lb"), ("1", "lb"), ("2", "oz")))  # 4.125 lb
    chicken = only(result, "chicken breast")
    assert (chicken.packages, chicken.qty, chicken.est_cost_cents) == (2, Decimal(6), 2598)
    assert chicken.leftover_qty == Decimal("1.875")


@pytest.mark.parametrize(
    ("spelling", "expected"),
    [
        ("Cups", "cup"),
        ("tablespoons", "tbsp"),
        ("QT", "quart"),
        ("fl. oz", "fl oz"),
        ("pkg", "package"),
    ],
)
def test_unit_spellings_normalize(spelling: str, expected: str) -> None:
    assert normalize_unit(spelling) == expected


def test_volume_units_merge_into_one_package_unit() -> None:
    meals = [
        meal(0, recipe(0, [line(MILK, "2", "Cups")])),
        meal(1, recipe(1, [line(MILK, "1", "quart")])),
        meal(2, recipe(2, [line(MILK, "16", "tablespoons")])),
    ]
    milk = only(build(meals), "milk")
    assert milk.needed_qty == Decimal("0.438")  # gal: 0.125 + 0.25 + 0.0625, each meal rounded up
    assert (milk.qty, milk.unit, milk.est_cost_cents) == (Decimal(1), "gal", 399)


def test_count_units_convert_dozen_to_each() -> None:
    result = build([meal(0, recipe(0, [line(EGGS, "14", "each")]))])
    eggs = only(result, "egg")
    assert eggs.needed_qty == Decimal("1.167")  # rounded up to 3 places
    assert (eggs.packages, eggs.qty, eggs.unit, eggs.est_cost_cents) == (
        2,
        Decimal(2),
        "dozen",
        900,
    )


def test_natural_units_do_not_mix() -> None:
    # A bunch is not an each: the cilantro is sold by the bunch, the recipe counts sprigs.
    meals = [
        meal(0, recipe(0, [line(CILANTRO, "1", "bunch")])),
        meal(1, recipe(1, [line(CILANTRO, "1", "bunch")])),
        meal(2, recipe(2, [line(CILANTRO, "3", "each")])),
    ]
    result = build(meals)
    bunches = [i for i in result.items if i.unit == "bunch"]
    sprigs = [i for i in result.items if i.unit == "each"]
    assert [(b.packages, b.est_cost_cents) for b in bunches] == [(2, 198)]
    assert [(s.needed_qty, s.est_cost_cents) for s in sprigs] == [(Decimal(3), None)]


class TestPantry:
    meals = chicken_week(("2", "lb"), ("12", "oz"), ("1", "lb"))  # 3.75 lb: two packages

    def test_stock_is_subtracted_before_rounding(self) -> None:
        assert only(build(self.meals), "chicken breast").packages == 2
        result = build(self.meals, [held(CHICKEN, "16", "oz")])  # 2.75 lb left to buy
        chicken = only(result, "chicken breast")
        assert (chicken.packages, chicken.est_cost_cents) == (1, 1299)
        assert chicken.needed_qty == Decimal("3.75")  # still what the recipes need
        assert chicken.leftover_qty == Decimal("0.25")
        assert chicken.in_pantry is False

    def test_stock_that_covers_the_need_costs_nothing(self) -> None:
        chicken = only(build(self.meals, [held(CHICKEN, "4", "lb")]), "chicken breast")
        assert chicken.in_pantry is True
        assert (chicken.est_cost_cents, chicken.packages) == (0, 0)
        assert (chicken.qty, chicken.unit) == (Decimal("3.75"), "lb")  # shown struck through

    def test_have_some_covers_everything(self) -> None:
        result = build(self.meals, [held(CHICKEN, None, None)])
        chicken = only(result, "chicken breast")
        assert chicken.in_pantry is True and chicken.est_cost_cents == 0
        assert result.total_est_cents == STAPLES_ALLOWANCE_CENTS

    def test_zero_stock_covers_nothing(self) -> None:
        assert only(build(self.meals, [held(CHICKEN, "0", "lb")]), "chicken breast").packages == 2

    def test_stock_in_a_unit_that_cannot_convert_is_ignored(self) -> None:
        chicken = only(build(self.meals, [held(CHICKEN, "9", "cup")]), "chicken breast")
        assert chicken.packages == 2

    def test_stock_is_rounded_down_and_need_up(self) -> None:
        # 0.0005 oz of stock is worth 0 milli-lb; 1 oz of need is 0.0625 lb exactly.
        meals = chicken_week(("3", "lb"), ("1", "oz"))
        chicken = only(build(meals, [held(CHICKEN, "0.001", "oz")]), "chicken breast")
        assert chicken.packages == 2

    def test_pantry_covers_each_unit_group_it_converts_into(self) -> None:
        meals = [meal(0, recipe(0, [line(CUMIN, "3", "tsp")]))]
        cumin = only(build(meals, [held(CUMIN, "1", "tbsp")]), "cumin")
        assert cumin.in_pantry is True and cumin.est_cost_cents == 0


class TestStaples:
    def test_staples_are_listed_at_no_cost_and_covered_by_the_allowance(self) -> None:
        meals = [
            meal(0, recipe(0, [line(SALT, "2", "oz")])),
            meal(1, recipe(1, [line(SALT, "30", "oz")])),
        ]
        result = build(meals)
        salt = only(result, "salt")
        assert (salt.in_pantry, salt.est_cost_cents, salt.packages) == (True, 0, 0)
        assert salt.needed_qty == Decimal(32)
        assert result.purchases_cents == 0
        assert result.total_est_cents == STAPLES_ALLOWANCE_CENTS
        assert result.unpriced_count == 0

    def test_a_staple_in_spoons_is_still_free(self) -> None:
        salt = only(build([meal(0, recipe(0, [line(SALT, "2", "tsp")]))]), "salt")
        assert (salt.unit, salt.in_pantry, salt.est_cost_cents) == ("tsp", True, 0)


class TestWhatDoesNotFit:
    def test_a_unit_that_cannot_convert_stays_on_the_list_unpriced(self) -> None:
        meals = [
            meal(0, recipe(0, [line(CUMIN, "1", "tsp")])),
            meal(1, recipe(1, [line(CUMIN, "1", "tbsp"), line(CUMIN, "1", "teaspoon")])),
        ]
        result = build(meals)
        cumin = only(result, "cumin")
        assert (cumin.needed_qty, cumin.unit) == (Decimal(5), "tsp")
        assert (cumin.qty, cumin.est_cost_cents, cumin.packages) == (Decimal(5), None, 0)
        assert result.unpriced_count == 1
        assert result.purchases_cents == 0

    def test_priced_and_unpriced_units_of_one_ingredient_are_separate_lines(self) -> None:
        meals = [meal(0, recipe(0, [line(CUMIN, "1", "oz"), line(CUMIN, "2", "tsp")]))]
        cumin = [i for i in build(meals).items if i.display_name == "cumin"]
        assert sorted((i.unit, i.est_cost_cents) for i in cumin) == [("oz", 349), ("tsp", None)]

    def test_an_ingredient_nobody_can_price_is_listed_unpriced(self) -> None:
        result = build([meal(0, recipe(0, [line(RICE, "1", "lb")]))])
        rice = only(result, "white rice")
        assert (rice.qty, rice.unit, rice.est_cost_cents, rice.price_source) == (
            Decimal(1),
            "lb",
            None,
            None,
        )
        assert result.unpriced_count == 1

    def test_unpriced_ingredient_is_reduced_by_the_pantry_without_rounding(self) -> None:
        meals = [meal(0, recipe(0, [line(RICE, "2", "lb")]))]
        rice = only(build(meals, [held(RICE, "8", "oz")]), "white rice")
        assert (rice.qty, rice.needed_qty, rice.est_cost_cents) == (
            Decimal("1.5"),
            Decimal(2),
            None,
        )
        covered = only(build(meals, [held(RICE, "2", "lb")]), "white rice")
        assert (covered.in_pantry, covered.est_cost_cents) == (True, 0)

    def test_lines_without_a_quantity_are_listed_but_add_no_demand(self) -> None:
        meals = [
            meal(
                0,
                recipe(
                    0, [line(CUMIN, None, None), line(MILK, "1", "cup"), line(MILK, None, None)]
                ),
            )
        ]
        result = build(meals)
        cumin = only(result, "cumin")
        assert (cumin.qty, cumin.unit, cumin.est_cost_cents, cumin.in_pantry) == (
            None,
            None,
            None,
            False,
        )
        milk = only(result, "milk")
        assert milk.needed_qty == Decimal("0.063")  # the "milk, to taste" line adds nothing
        covered = only(build(meals, [held(CUMIN, None, None)]), "cumin")
        assert (covered.in_pantry, covered.est_cost_cents) == (True, 0)

    def test_optional_and_zero_lines_are_skipped(self) -> None:
        meals = [
            meal(0, recipe(0, [line(MILK, "1", "gal", optional=True), line(EGGS, "0", "each")]))
        ]
        assert build(meals).items == ()

    def test_unmatched_lines_merge_by_text_and_unit(self) -> None:
        meals = [
            meal(0, recipe(0, [line(None, "1", "can", raw="Coconut milk")])),
            meal(1, recipe(1, [line(None, "2", "cans", raw="coconut   MILK")])),
            meal(2, recipe(2, [line(None, "1", "cup", raw="coconut milk")])),
        ]
        result = build(meals)
        raws = [i for i in result.items if i.ingredient_id is None]
        assert sorted((i.unit, i.qty) for i in raws) == [("can", Decimal(3)), ("cup", Decimal(1))]
        assert {i.category for i in raws} == {"other"}
        assert all(i.est_cost_cents is None for i in raws)
        assert result.unpriced_count == 2

    def test_a_meal_with_no_base_servings_is_not_scaled(self) -> None:
        r = recipe(0, [line(MILK, "1", "gal")], servings=None)
        assert only(build([meal(0, r, servings=4)]), "milk").needed_qty == Decimal(1)


def test_staples_allowance_is_configurable() -> None:
    result = build_grocery_list([], CATALOG, QUOTES, {}, staples_allowance_cents=0)
    assert (result.items, result.total_est_cents) == ((), 0)


def test_scaling_follows_the_meal_servings() -> None:
    r = recipe(0, [line(MILK, "1", "cup")], servings=2)
    assert only(build([meal(0, r, servings=6)]), "milk").needed_qty == Decimal("0.188")


def test_list_is_in_aisle_order_then_by_name() -> None:
    meals = [
        meal(
            0,
            recipe(
                0,
                [
                    line(None, "1", "can", raw="coconut milk"),
                    line(CUMIN, "1", "oz"),
                    line(RICE, "1", "lb"),
                    line(MILK, "1", "gal"),
                    line(EGGS, "6", "each"),
                    line(CHICKEN, "1", "lb"),
                    line(CILANTRO, "1", "bunch"),
                ],
            ),
        )
    ]
    result = build(meals)
    assert [i.display_name for i in result.items] == [
        "cilantro", "chicken breast", "egg", "milk", "white rice", "cumin", "coconut milk",
    ]  # fmt: skip
    groups = group_by_aisle(result.items)
    assert [g.category for g in groups] == [
        "produce", "meat_seafood", "dairy_eggs", "pantry_dry", "spices", "other",
    ]  # fmt: skip
    dairy = next(g for g in groups if g.category == "dairy_eggs")
    assert dairy.subtotal_cents == 450 + 399
    assert sum(g.subtotal_cents for g in groups) == result.purchases_cents


def test_every_category_has_an_aisle() -> None:
    from mise.db.models import _ingredient_category

    assert set(_ingredient_category.enums) == set(AISLE_ORDER)
    assert aisle_of(None) == "other" and aisle_of("mystery") == "other"


def test_total_matches_what_the_planner_prices() -> None:
    """The list is priced with the planner's own quantity rules, so the totals agree."""
    meals = [
        meal(
            0,
            recipe(0, [line(CHICKEN, "1", "lb"), line(MILK, "3", "cup"), line(EGGS, "5", "each")]),
            4,
        ),
        meal(
            2,
            recipe(
                2, [line(CHICKEN, "10", "oz"), line(CILANTRO, "1", "bunch"), line(SALT, "1", "tsp")]
            ),
        ),
        meal(
            5,
            recipe(
                5, [line(CHICKEN, "14", "oz"), line(MILK, "1", "pint"), line(EGGS, "3", "each")]
            ),
            3,
        ),
    ]
    pantry = [held(CHICKEN, "20", "oz"), held(EGGS, "2", "each")]
    result = build(meals, pantry)

    catalog = {
        iid: IngredientInfo(
            iid, e.name, QUOTES[iid].package_size, QUOTES[iid].package_unit, e.is_staple
        )
        for iid, e in CATALOG.items()
        if iid in QUOTES
    }
    supplies = supplies_for(catalog, QUOTES, {p.ingredient_id: p for p in pantry})
    demand: dict[uuid.UUID, int] = {}
    for m in meals:
        for iid, qty in recipe_quantities(m.recipe, m.servings, supplies).items():
            demand[iid] = demand.get(iid, 0) + qty
    planner_cents = 0
    for iid, need in demand.items():
        s = supplies[iid]
        assert s.unit is not None
        planner_cents += purchase_line(
            need_qty=Decimal(need) / 1000,
            need_unit=s.unit,
            have_qty=None if s.pantry is None else Decimal(s.pantry) / 1000,
            have_unit=s.unit,
            package_size=Decimal(s.size) / 1000,
            package_unit=s.unit,
            package_price_cents=s.price_cents,
            is_staple=s.staple,
        ).cost_cents
    assert planner_cents > 0
    assert result.purchases_cents == planner_cents
    assert result.total_est_cents == planner_cents + STAPLES_ALLOWANCE_CENTS


def test_quote_from_a_user_override_is_reported() -> None:
    quotes = {**QUOTES, MILK: quote(MILK, "0.5", "gal", 250, "user")}
    milk = only(build([meal(0, recipe(0, [line(MILK, "1", "gal")]))], quotes=quotes), "milk")
    assert (milk.packages, milk.est_cost_cents, milk.price_source) == (2, 500, "user")
