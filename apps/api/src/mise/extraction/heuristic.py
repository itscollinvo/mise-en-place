"""Thin-text heuristic (SSD 4.3): is tier-1 text enough to be worth structuring on its own?

Passes with at least 3 lines that hold a quantity plus a unit, or an "Ingredients" header. Either
way tier 1 still runs the structuring call; a failing text only marks the job as needing tier 2.
"""

import re

MIN_QUANTITY_LINES = 3

_NUMBER = r"(?:\d+(?:[.,]\d+)?(?:\s*/\s*\d+)?|[¼½¾⅐-⅞])"
_UNIT = (
    r"(?:cups?|tbsps?|tablespoons?|tsps?|teaspoons?|grams?|g|kgs?|kilograms?|oz|ounces?|"
    r"lbs?|pounds?|mls?|milliliters?|litres?|liters?|l|cloves?|cans?)"
)
QUANTITY_UNIT = re.compile(rf"(?<![\w.]){_NUMBER}\s*{_UNIT}\b", re.IGNORECASE)
INGREDIENTS_HEADER = re.compile(r"^[\W_]*ingredients?\b", re.IGNORECASE | re.MULTILINE)


def quantity_line_count(text: str) -> int:
    return sum(1 for line in text.splitlines() if QUANTITY_UNIT.search(line))


def has_ingredients_header(text: str) -> bool:
    return INGREDIENTS_HEADER.search(text) is not None


def text_is_sufficient(text: str) -> bool:
    """Pure decision: True when tier-1 text looks like it carries an ingredient list."""
    return quantity_line_count(text) >= MIN_QUANTITY_LINES or has_ingredients_header(text)
