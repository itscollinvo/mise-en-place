from decimal import Decimal as D

import pytest

from mise.pricing.packages import (
    STAPLES_ALLOWANCE_CENTS,
    PurchaseLine,
    UnitError,
    convert,
    normalize_unit,
    plan_cost,
    purchase_line,
)


def line(**kw: object) -> PurchaseLine:
    args: dict[str, object] = {
        "need_qty": D(1),
        "need_unit": "lb",
        "have_qty": D(0),
        "have_unit": None,
        "package_size": D(1),
        "package_unit": "lb",
        "package_price_cents": 300,
    }
    return purchase_line(**{**args, **kw})  # type: ignore[arg-type]


# --- units ---


@pytest.mark.parametrize(
    ("qty", "src", "dst", "expected"),
    [
        (D(16), "oz", "lb", D(1)),
        (D(2), "lb", "oz", D(32)),
        (D(1), "kg", "g", D(1000)),
        (D(48), "tsp", "cup", D(1)),
        (D(3), "tbsp", "fl oz", D("1.5")),
        (D(1), "gal", "quart", D(4)),
        (D(2), "pint", "cup", D(4)),
        (D(1), "liter", "ml", D(1000)),
        (D(1), "dozen", "each", D(12)),
        (D(5), "bunch", "bunches", D(5)),
        (D("1.5"), "Pounds", "LB", D("1.5")),
    ],
)
def test_convert(qty: D, src: str, dst: str, expected: D) -> None:
    assert convert(qty, src, dst) == expected


@pytest.mark.parametrize(
    ("src", "dst"),
    [("lb", "cup"), ("oz", "fl oz"), ("each", "bunch"), ("head", "lb"), ("gal", "each")],
)
def test_incompatible_units_are_refused(src: str, dst: str) -> None:
    with pytest.raises(UnitError, match="cannot convert"):
        convert(D(1), src, dst)


def test_unknown_unit() -> None:
    with pytest.raises(UnitError, match="unknown unit"):
        normalize_unit("smidgen")


# --- rounding ---


def test_rounds_up_to_whole_packages() -> None:
    r = line(need_qty=D("1.01"), package_size=D(1), package_price_cents=300)
    assert (r.packages, r.cost_cents) == (2, 600)
    assert r.waste_qty == D("0.99")


def test_exact_multiple_does_not_round_up() -> None:
    r = line(need_qty=D(32), need_unit="oz", package_size=D(1), package_unit="lb")
    assert (r.packages, r.cost_cents, r.waste_qty) == (2, 600, D(0))


def test_small_need_still_buys_one_package() -> None:
    r = line(need_qty=D(2), need_unit="tbsp", package_size=D(1), package_unit="pint")
    assert (r.packages, r.cost_cents) == (1, 300)


def test_converts_need_to_package_unit() -> None:
    r = line(need_qty=D(20), need_unit="oz", package_size=D(1), package_unit="lb")
    assert r.packages == 2


def test_pantry_reduces_purchase() -> None:
    r = line(need_qty=D(3), have_qty=D(2), have_unit="lb")
    assert (r.packages, r.buy_qty) == (1, D(1))


def test_pantry_in_other_unit_of_same_dimension() -> None:
    r = line(need_qty=D(2), have_qty=D(16), have_unit="oz")
    assert r.buy_qty == D(1)


def test_pantry_covering_need_buys_nothing() -> None:
    r = line(need_qty=D(1), have_qty=D(5), have_unit="lb")
    assert (r.packages, r.cost_cents, r.buy_qty, r.waste_qty) == (0, 0, D(0), D(0))


def test_pantry_with_null_qty_covers_fully() -> None:
    r = line(need_qty=D(100), have_qty=None, have_unit=None)
    assert (r.packages, r.cost_cents) == (0, 0)


def test_pantry_quantity_in_incompatible_unit_is_refused() -> None:
    with pytest.raises(UnitError):
        line(have_qty=D(1), have_unit="cup")


def test_need_in_incompatible_unit_is_refused() -> None:
    with pytest.raises(UnitError):
        line(need_unit="cup")


def test_have_unit_required_with_quantity() -> None:
    with pytest.raises(UnitError):
        line(have_qty=D(1), have_unit=None)


def test_decimal_math_has_no_float_drift() -> None:
    # 0.3 / 0.1 is 2.9999999999999996 in floats and would round up to 4 packages.
    r = line(need_qty=D("0.3"), need_unit="kg", package_size=D("0.1"), package_unit="kg")
    assert r.packages == 3


@pytest.mark.parametrize(
    "kw",
    [{"need_qty": D(-1)}, {"package_size": D(0)}, {"package_price_cents": -1}, {"have_qty": D(-1)}],
)
def test_invalid_inputs(kw: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        line(**kw)


# --- staples ---


def test_staple_costs_nothing_at_purchase() -> None:
    r = line(need_qty=D(5), is_staple=True)
    assert (r.packages, r.cost_cents) == (0, 0)


def test_plan_cost_adds_the_staples_allowance_once() -> None:
    lines = [line(need_qty=D("1.5")), line(need_qty=D(5), is_staple=True)]
    assert STAPLES_ALLOWANCE_CENTS == 300
    assert plan_cost(lines) == 600 + 300


def test_plan_cost_of_empty_plan_is_the_allowance() -> None:
    assert plan_cost([]) == 300
    assert plan_cost([], staples_allowance_cents=0) == 0
