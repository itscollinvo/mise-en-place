"""Plain-text and CSV exports of a stored grocery list (SSD 7). Pure.

Every cell comes from user-editable text (recipe lines, ingredient names), so CSV cells that a
spreadsheet could read as a formula are neutralized (OWASP "CSV injection").
"""

import csv
import io
from decimal import Decimal

from mise.db.grocery import StoredItem, StoredList
from mise.grocery.aisles import AisleGroup, aisle_label, group_by_aisle

CSV_HEADER = ("Aisle", "Item", "Quantity", "Unit", "Estimated cost (USD)", "In pantry", "Checked")
# A cell that starts with one of these is a formula in Excel, Sheets and LibreOffice. Tab and
# carriage return can hide one behind whitespace.
_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r", "\n")


def money(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02d}"


def quantity(qty: Decimal | None) -> str:
    """3.000 -> '3', 1.500 -> '1.5'; no exponent."""
    if qty is None:
        return ""
    return format(qty.normalize(), "f")


def csv_cell(value: str) -> str:
    """The cell as it is written to a CSV file: a leading apostrophe turns a formula into text."""
    if value.lstrip(" ").startswith(_FORMULA_STARTS):
        return "'" + value
    return value


def to_csv(stored: StoredList) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    writer.writerow(CSV_HEADER)
    for group in group_by_aisle(stored.items):
        for item in group.items:
            writer.writerow(
                (
                    csv_cell(aisle_label(group.category)),
                    csv_cell(item.display_name),
                    quantity(item.qty),
                    csv_cell(item.unit or ""),
                    "" if item.est_cost_cents is None else money(item.est_cost_cents),
                    "yes" if item.in_pantry else "no",
                    "yes" if item.checked else "no",
                )
            )
    return out.getvalue()


def _one_line(value: str) -> str:
    return " ".join(value.split())


def _text_line(item: StoredItem) -> str:
    parts = [_one_line(item.display_name)]
    amount = " ".join(p for p in (quantity(item.qty), _one_line(item.unit or "")) if p)
    if item.in_pantry:
        parts.append("have it")
    else:
        if amount:
            parts.append(amount)
        parts.append(
            "unpriced" if item.est_cost_cents is None else f"${money(item.est_cost_cents)}"
        )
    return f"[{'x' if item.checked else ' '}] " + " - ".join(parts)


def to_text(stored: StoredList) -> str:
    groups: list[AisleGroup[StoredItem]] = group_by_aisle(stored.items)
    lines = ["Grocery list"]
    if stored.total_est_cents is not None:
        lines.append(f"Estimated total: ${money(stored.total_est_cents)}")
    for group in groups:
        lines += ["", f"{aisle_label(group.category).upper()} (${money(group.subtotal_cents)})"]
        lines += [_text_line(item) for item in group.items]
    return "\n".join(lines) + "\n"
