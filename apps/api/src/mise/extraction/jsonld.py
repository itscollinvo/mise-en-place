"""schema.org Recipe JSON-LD: find it in a page and map it to the structured-recipe shape (SSD 4.2).

Pure functions, no network. `recipe_from_html` returns a dict shaped like the model's answer
(`save_recipe` schema) so the same `build_draft` canonicalization runs for both paths, or None when
the page has no Recipe block. A field the page does not provide stays empty (null, empty list): it
is never guessed. Nothing here logs page content.
"""

import html
import json
import re
from html.parser import HTMLParser
from typing import Any, get_args

from mise.schemas.profile import Cuisine

_CUISINES = set(get_args(Cuisine)) - {"other"}
_MAX_DEPTH = 6
_MAX_QTY = 9999
_MIN_SERVINGS, _MAX_SERVINGS = 1, 24

# --- finding the blocks ---------------------------------------------------------------------


class _LdScripts(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.blocks: list[str] = []
        self._buf: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "script":
            kind = (dict(attrs).get("type") or "").lower().split(";")[0].strip()
            self._buf = [] if kind == "application/ld+json" else None

    def handle_data(self, data: str) -> None:
        if self._buf is not None:
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._buf is not None:
            self.blocks.append("".join(self._buf))
            self._buf = None


def ld_blocks(page: str) -> list[Any]:
    """Every parseable `application/ld+json` block of the page, in document order."""
    parser = _LdScripts()
    try:
        parser.feed(page)
        parser.close()
    except Exception:  # noqa: BLE001 - malformed markup must never fail an import
        pass
    out: list[Any] = []
    for raw in parser.blocks:
        text = raw.strip()
        if text.startswith("<!--"):
            text = text.removeprefix("<!--").removesuffix("-->").strip()
        try:
            out.append(json.loads(text, strict=False))
        except ValueError:
            continue
    return out


def _is_recipe(node: dict[str, Any]) -> bool:
    kind = node.get("@type")
    kinds = kind if isinstance(kind, list) else [kind]
    return any(isinstance(k, str) and k.rsplit("/", 1)[-1] == "Recipe" for k in kinds)


def find_recipe(blocks: list[Any], _depth: int = 0) -> dict[str, Any] | None:
    """The first Recipe: a bare object, a list item, or nested in `@graph` or `mainEntity`."""
    if _depth > _MAX_DEPTH:
        return None
    for node in blocks:
        if isinstance(node, list):
            found = find_recipe(node, _depth + 1)
        elif isinstance(node, dict):
            if _is_recipe(node):
                return node
            nested = [node[k] for k in ("@graph", "mainEntity", "mainEntityOfPage") if k in node]
            found = find_recipe(nested, _depth + 1)
        else:
            continue
        if found is not None:
            return found
    return None


# --- field mapping --------------------------------------------------------------------------

_TAGS = re.compile(r"<[^>]*>")
_BLOCK_TAGS = re.compile(r"(?i)<br\s*/?>|</?(?:p|li|div)\b[^>]*>")
_WS = re.compile(r"\s+")


def clean(value: Any) -> str:
    """Plain text of a JSON-LD string: tags dropped, entities decoded, whitespace collapsed."""
    if not isinstance(value, str):
        return ""
    spaced = _BLOCK_TAGS.sub(" ", value)
    return _WS.sub(" ", html.unescape(_TAGS.sub("", spaced))).strip()


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [] if value is None else [value]


def parse_steps(value: Any, _depth: int = 0) -> list[str]:
    """recipeInstructions: a string, a list of strings, HowToStep objects or HowToSection groups."""
    if _depth > _MAX_DEPTH:
        return []
    steps: list[str] = []
    if isinstance(value, str):
        # One string often holds the whole method, one step per line.
        raw = re.sub(r"(?i)<br\s*/?>|</p>|</li>", "\n", value)
        steps = [t for line in raw.splitlines() if (t := clean(line))]
    elif isinstance(value, list):
        for item in value:
            steps.extend(parse_steps(item, _depth + 1))
    elif isinstance(value, dict):
        if "itemListElement" in value:
            steps.extend(parse_steps(value["itemListElement"], _depth + 1))
        else:
            text = clean(value.get("text")) or clean(value.get("name"))
            if text:
                steps.append(text)
    return steps


_FRACTIONS = {"½": "1/2", "⅓": "1/3", "⅔": "2/3", "¼": "1/4", "¾": "3/4", "⅛": "1/8"}
_QTY = re.compile(
    r"^(?P<qty>\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?)(?:\s*-\s*\d+(?:\.\d+)?)?\s*(?P<rest>.*)$"
)
_UNITS = {
    "tsp": "tsp", "teaspoon": "tsp", "teaspoons": "tsp", "tbsp": "tbsp", "tablespoon": "tbsp",
    "tablespoons": "tbsp", "cup": "cup", "cups": "cup", "oz": "oz", "ounce": "oz",
    "ounces": "oz", "lb": "lb", "lbs": "lb", "pound": "lb", "pounds": "lb", "g": "g",
    "gram": "g", "grams": "g", "kg": "kg", "kilogram": "kg", "kilograms": "kg", "ml": "ml",
    "milliliter": "ml", "milliliters": "ml", "l": "l", "liter": "l", "liters": "l",
    "pint": "pint", "pints": "pint", "quart": "quart", "quarts": "quart", "gallon": "gallon",
    "gallons": "gallon", "clove": "clove", "cloves": "clove", "bunch": "bunch",
    "bunches": "bunch", "can": "can", "cans": "can", "pinch": "pinch", "slice": "slice",
    "slices": "slice", "package": "package", "packages": "package",
}  # fmt: skip


def _to_number(text: str) -> float | None:
    try:
        total = 0.0
        for part in text.split():
            if "/" in part:
                num, den = part.split("/")
                total += int(num) / int(den)
            else:
                total += float(part)
    except (ValueError, ZeroDivisionError):
        return None
    return round(total, 3) if 0 < total <= _MAX_QTY else None


def parse_ingredient(raw: str) -> dict[str, Any]:
    """A simple line parser: quantity, a known unit, the name, and a note after a comma.

    The raw text is always kept. A line it cannot read keeps the whole text as the name.
    """
    text = clean(raw)
    for glyph, plain in _FRACTIONS.items():
        text = re.sub(rf"(\d)\s*{glyph}", rf"\1 {plain}", text).replace(glyph, plain)
    qty: float | None = None
    unit: str | None = None
    name = text
    m = _QTY.match(text)
    if m:
        qty = _to_number(m.group("qty"))
    if m and qty is not None:
        name = m.group("rest")
        first, _, tail = name.partition(" ")
        key = first.lower().rstrip(".,")
        if key in _UNITS:
            unit, name = _UNITS[key], tail.strip()
        name = re.sub(r"^of\s+", "", name, flags=re.IGNORECASE)
    prep: str | None = None
    if "," in name:
        name, _, rest = name.partition(",")
        prep = rest.strip() or None
    name = name.strip() or text
    return {
        "raw_text": text,
        "name": name,
        "qty": qty,
        "unit": unit,
        "prep_note": prep,
        "optional": bool(re.search(r"\boptional\b", text, re.IGNORECASE)),
    }


_ISO = re.compile(
    r"^P(?:(?P<d>\d+)D)?(?:T(?:(?P<h>\d+)H)?(?:(?P<m>\d+)M)?(?:(?P<s>\d+(?:\.\d+)?)S)?)?$"
)


def parse_minutes(value: Any) -> int | None:
    """An ISO 8601 duration (PT1H30M) in whole minutes, rounded up. None when absent or zero."""
    if not isinstance(value, str):
        return None
    m = _ISO.match(value.strip().upper())
    if not m or not any(m.groupdict().values()):
        return None
    seconds = (
        int(m["d"] or 0) * 86400
        + int(m["h"] or 0) * 3600
        + int(m["m"] or 0) * 60
        + float(m["s"] or 0)
    )
    minutes = -(-int(seconds) // 60)
    return minutes if 0 < minutes <= 1440 else None


def parse_servings(value: Any) -> int | None:
    """The first integer in recipeYield ("4", 4, "Serves 6 people", ["4", "4 servings"])."""
    for item in _as_list(value):
        m = re.search(r"\d+", str(item))
        if m:
            n = int(m.group())
            return n if _MIN_SERVINGS <= n <= _MAX_SERVINGS else None
    return None


def parse_cuisine(value: Any) -> str | None:
    """A controlled-list cuisine when recipeCuisine matches one, else None (never guessed)."""
    for item in _as_list(value):
        if isinstance(item, str):
            key = re.sub(r"[\s\-/]+", "_", item.strip().lower())
            if key in _CUISINES:
                return key
    return None


def parse_author(value: Any) -> str | None:
    for item in _as_list(value):
        name = clean(item.get("name")) if isinstance(item, dict) else clean(item)
        if name:
            return name[:100]
    return None


def recipe_fields(node: dict[str, Any]) -> dict[str, Any]:
    """Map a Recipe node. The result has the `save_recipe` answer's keys plus `author_handle`."""
    ingredients = [parse_ingredient(s) for s in _as_list(node.get("recipeIngredient")) if clean(s)]
    steps = [
        {"text": t, "timer_seconds": None} for t in parse_steps(node.get("recipeInstructions"))
    ]
    title = clean(node.get("name"))
    missing = [
        label
        for label, absent in (
            ("title", not title),
            ("ingredients", not ingredients),
            ("steps", not steps),
        )
        if absent
    ]
    return {
        "is_recipe": True,
        "is_recipe_complete": not missing,
        "confidence": 0.9,
        "missing": missing,
        "title": title,
        "servings": parse_servings(node.get("recipeYield")),
        "cook_minutes": parse_minutes(node.get("totalTime")) or parse_minutes(node.get("cookTime")),
        "cuisine": parse_cuisine(node.get("recipeCuisine")),
        "flavor_tags": [],
        "texture_tags": [],
        "yields_leftovers": False,
        "leftover_servings": None,
        "leftover_base_tag": None,
        "consumes_leftover_tag": None,
        "ingredients": ingredients,
        "steps": steps,
        "author_handle": parse_author(node.get("author")),
    }


def recipe_from_html(page: str) -> dict[str, Any] | None:
    """The mapped first Recipe of the page, or None when it has no Recipe JSON-LD."""
    node = find_recipe(ld_blocks(page))
    return recipe_fields(node) if node is not None else None


def is_complete(fields: dict[str, Any]) -> bool:
    """Title, at least one ingredient and at least one step: enough to skip the model."""
    return bool(fields["title"] and fields["ingredients"] and fields["steps"])
