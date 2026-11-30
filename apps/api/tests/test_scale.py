from decimal import Decimal as D

import pytest

from mise.recipes.scale import ScaleError, quantize_qty, scale_qty, scale_quantities


def test_same_servings_is_identity() -> None:
    assert scale_qty(D("1.5"), 4, 4) == D("1.500")


@pytest.mark.parametrize(
    ("qty", "frm", "to", "expected"),
    [
        ("2", 4, 8, "4.000"),
        ("2", 4, 2, "1.000"),
        ("1", 3, 1, "0.333"),
        ("2", 3, 1, "0.667"),
        ("1", 3, 2, "0.667"),
        ("0.5", 4, 6, "0.750"),
        ("0", 4, 12, "0.000"),
        ("0.001", 2, 1, "0.001"),  # 0.0005 rounds half up
        ("0.001", 3, 1, "0.000"),  # 0.000333 rounds down
        ("1.25", 2, 24, "15.000"),
        ("100", 1, 24, "2400.000"),
    ],
)
def test_scale_values(qty: str, frm: int, to: int, expected: str) -> None:
    out = scale_qty(D(qty), frm, to)
    assert out == D(expected)
    assert out is not None
    assert out.as_tuple().exponent == -3


def test_none_stays_none() -> None:
    assert scale_qty(None, 4, 8) is None


def test_uses_decimal_not_float() -> None:
    # 0.1 * 3 in float is 0.30000000000000004; Decimal gives an exact answer.
    assert scale_qty(D("0.1"), 1, 3) == D("0.300")
    assert isinstance(scale_qty(D("0.1"), 1, 3), D)


def test_round_trip_is_stable_for_exact_ratios() -> None:
    up = scale_qty(D("1.5"), 2, 6)
    assert up == D("4.5")
    assert scale_qty(up, 6, 2) == D("1.500")


def test_single_rounding_step() -> None:
    # Multiply first, divide once: 1/3 * 3 stays exactly 1, not 0.999.
    assert scale_qty(D("1"), 3, 9) == D("3.000")


def test_scale_quantities_keeps_order_and_nones() -> None:
    assert scale_quantities([D("1"), None, D("0.5")], 2, 4) == [D("2.000"), None, D("1.000")]


@pytest.mark.parametrize(("frm", "to"), [(0, 4), (4, 0), (-1, 4), (4, -2)])
def test_rejects_non_positive_servings(frm: int, to: int) -> None:
    with pytest.raises(ScaleError):
        scale_qty(D("1"), frm, to)


def test_rejects_negative_qty() -> None:
    with pytest.raises(ScaleError):
        scale_qty(D("-1"), 2, 4)


def test_quantize_half_up() -> None:
    assert quantize_qty(D("0.0005")) == D("0.001")
    assert quantize_qty(D("2.5")) == D("2.500")
