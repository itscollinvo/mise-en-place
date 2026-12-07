"""Plain-text and CSV exports, share tokens and the public view's shape. Pure: no database."""

import csv
import io
import re
import uuid
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from grocery_fakes import NOW
from mise.db.grocery import StoredItem, StoredList
from mise.grocery.aisles import AISLE_LABELS, AISLE_ORDER, aisle_label
from mise.grocery.export import CSV_HEADER, csv_cell, money, quantity, to_csv, to_text
from mise.grocery.share import SHARE_TTL, is_share_token, new_share_token
from mise.schemas.grocery import list_out, shared_out


def item(
    name: str,
    *,
    category: str | None = "produce",
    qty: str | None = "1",
    unit: str | None = "lb",
    cents: int | None = 100,
    in_pantry: bool = False,
    checked: bool = False,
) -> StoredItem:
    return StoredItem(
        id=uuid.uuid4(),
        ingredient_id=None,
        display_name=name,
        qty=None if qty is None else Decimal(qty),
        unit=unit,
        needed_qty=None,
        est_cost_cents=cents,
        category=category,
        in_pantry=in_pantry,
        checked=checked,
        used_by=(uuid.uuid4(),),
    )


def stored(*items: StoredItem, total: int | None = 1500) -> StoredList:
    return StoredList(uuid.uuid4(), uuid.uuid4(), total, NOW, tuple(items))


def rows(text: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(text, newline="")))


# --- tokens ---


def test_tokens_are_random_url_safe_and_43_characters() -> None:
    tokens = {new_share_token() for _ in range(500)}
    assert len(tokens) == 500
    assert all(is_share_token(t) and len(t) == 43 for t in tokens)
    # 256 bits: the alphabet is the base64url one
    assert all(re.fullmatch(r"[A-Za-z0-9_-]+", t) for t in tokens)


@pytest.mark.parametrize(
    "value",
    ["", "short", "a" * 42, "a" * 44, "a" * 42 + "!", "a" * 42 + " ", "a" * 42 + "\n", "é" * 43],
)
def test_other_shapes_are_not_tokens(value: str) -> None:
    assert not is_share_token(value)


def test_the_link_lives_for_seven_days() -> None:
    assert SHARE_TTL == timedelta(days=7)


# --- numbers ---


def test_money_and_quantity() -> None:
    assert [money(c) for c in (0, 5, 99, 100, 1299, 123456)] == [
        "0.00",
        "0.05",
        "0.99",
        "1.00",
        "12.99",
        "1234.56",
    ]
    assert quantity(None) == ""
    assert quantity(Decimal("3.000")) == "3"
    assert quantity(Decimal("1.500")) == "1.5"
    assert quantity(Decimal("100.000")) == "100"  # no exponent form
    assert quantity(Decimal("0.125")) == "0.125"


# --- CSV ---


@pytest.mark.parametrize("start", ["=", "+", "-", "@", "\t", "\r", "\n"])
def test_formula_cells_become_text(start: str) -> None:
    assert csv_cell(f"{start}1+1") == f"'{start}1+1"
    assert csv_cell(f"  {start}1+1") == f"'  {start}1+1"  # blanks do not hide a formula


@pytest.mark.parametrize("cell", ["milk", "1 + 1", "a=b", "x-y", "me@home", "", " ", "'=x"])
def test_ordinary_cells_are_untouched(cell: str) -> None:
    assert csv_cell(cell) == cell


def test_csv_has_a_header_aisle_order_and_one_row_per_item() -> None:
    data = stored(
        item("zucchini", cents=250, qty="2", unit="lb", checked=True),
        item("chicken", category="meat_seafood", qty="3.000", unit="lb", cents=1299),
        item("salt", category="spices", qty=None, unit=None, cents=0, in_pantry=True),
        item("mystery", category=None, qty="1", unit=None, cents=None),
    )
    out = to_csv(data)
    assert out.endswith("\r\n")
    parsed = rows(out)
    assert tuple(parsed[0]) == CSV_HEADER
    # Walk order: produce, meat, spices, other. (The given order is the caller's.)
    assert [r[1] for r in parsed[1:]] == ["zucchini", "chicken", "salt", "mystery"]
    assert parsed[1] == ["Produce", "zucchini", "2", "lb", "2.50", "no", "yes"]
    assert parsed[2] == ["Meat & seafood", "chicken", "3", "lb", "12.99", "no", "no"]
    assert parsed[3] == ["Spices", "salt", "", "", "0.00", "yes", "no"]
    assert parsed[4] == ["Other", "mystery", "1", "", "", "no", "no"]


def test_csv_quotes_commas_quotes_and_newlines_and_round_trips() -> None:
    nasty = 'peppers, "hot"\nand sweet'
    parsed = rows(to_csv(stored(item(nasty))))
    assert parsed[1][1] == nasty
    assert len(parsed) == 2


def test_csv_neutralizes_every_formula_in_user_text() -> None:
    names = ['=HYPERLINK("http://evil","x")', "+1+1", "-2+3", "@SUM(A1)", "\t=1", "\r=1"]
    units = ["=cmd", "+x", "-x", "@x"]
    data = stored(*(item(n, unit=u) for n, u in zip(names, units * 2, strict=False)))
    for row in rows(to_csv(data))[1:]:
        for cell in (row[1], row[3]):
            assert not cell.lstrip(" ").startswith(("=", "+", "-", "@", "\t", "\r"))
    # The text is kept, with one apostrophe in front.
    assert rows(to_csv(data))[1][1] == "'" + names[0]


def test_csv_numbers_are_never_prefixed() -> None:
    parsed = rows(to_csv(stored(item("milk", qty="1.5", cents=399))))
    assert parsed[1][2] == "1.5" and parsed[1][4] == "3.99"


# --- text ---


def test_text_export_groups_by_aisle_with_subtotals_and_marks() -> None:
    data = stored(
        item("zucchini", cents=250, qty="2", unit="lb", checked=True),
        item("basil", cents=99, qty="1", unit="bunch"),
        item("chicken", category="meat_seafood", qty="3", unit="lb", cents=1299),
        item("salt", category="spices", qty=None, unit=None, cents=0, in_pantry=True),
        item("mystery", category=None, qty="1", unit=None, cents=None),
        total=1948,
    )
    assert to_text(data) == (
        "Grocery list\n"
        "Estimated total: $19.48\n"
        "\n"
        "PRODUCE ($3.49)\n"
        "[x] zucchini - 2 lb - $2.50\n"
        "[ ] basil - 1 bunch - $0.99\n"
        "\n"
        "MEAT & SEAFOOD ($12.99)\n"
        "[ ] chicken - 3 lb - $12.99\n"
        "\n"
        "SPICES ($0.00)\n"
        "[ ] salt - have it\n"
        "\n"
        "OTHER ($0.00)\n"
        "[ ] mystery - 1 - unpriced\n"
    )


def test_text_export_keeps_one_line_per_item() -> None:
    out = to_text(stored(item("two\nlines\r\nhere", unit="a\tb")))
    assert "[ ] two lines here - 1 a b - $1.00\n" in out


def test_an_empty_list_still_exports() -> None:
    assert to_text(stored(total=None)) == "Grocery list\n"
    assert rows(to_csv(stored())) == [list(CSV_HEADER)]


# --- aisles ---


def test_every_aisle_has_a_label() -> None:
    assert set(AISLE_LABELS) == set(AISLE_ORDER)
    assert aisle_label("not-an-aisle") == "Other" and aisle_label(None) == "Other"


# --- the two views ---


def test_the_owner_view_has_subtotals_the_allowance_and_the_live_link_only() -> None:
    items = (
        item("basil", cents=99),
        item("chicken", category="meat_seafood", cents=1299),
        item("mystery", category=None, cents=None),
    )
    live = replace(
        stored(*items, total=1548), share_token="t" * 43, share_expires_at=NOW + SHARE_TTL
    )
    out = list_out(live, NOW)
    assert [(a.category, a.subtotal_cents) for a in out.aisles] == [
        ("produce", 99),
        ("meat_seafood", 1299),
        ("other", 0),
    ]
    assert out.staples_allowance_cents == 150 and out.unpriced_count == 1
    assert out.share is not None and out.share.path == "/share/" + "t" * 43
    # An expired or cleared link is not shown.
    assert list_out(live, NOW + SHARE_TTL).share is None
    assert list_out(replace(live, share_token=None, share_expires_at=None), NOW).share is None


def test_the_public_view_has_no_ids_no_check_state_and_no_pantry_items() -> None:
    items = (
        item("basil", cents=99, checked=True),
        item("salt", category="spices", cents=0, in_pantry=True),
    )
    data = replace(
        stored(*items, total=249), share_token="t" * 43, share_expires_at=NOW + SHARE_TTL
    )
    dumped = shared_out(data).model_dump(mode="json")
    assert dumped == {
        "total_est_cents": 249,
        "expires_at": (NOW + SHARE_TTL).isoformat().replace("+00:00", "Z"),
        "aisles": [
            {
                "category": "produce",
                "label": "Produce",
                "subtotal_cents": 99,
                "items": [{"name": "basil", "qty": 1.0, "unit": "lb", "est_cost_cents": 99}],
            }
        ],
    }
    text = str(dumped)
    for secret in (str(data.id), str(data.plan_id), str(items[0].id), str(items[0].used_by[0])):
        assert secret not in text
    assert "t" * 43 not in text
