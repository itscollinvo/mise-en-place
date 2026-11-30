"""Request/response JSON schemas and call settings for the LLM calls (SSD 4.3, 5.2, 9)."""

from typing import Any, get_args

from mise.schemas.profile import Cuisine

# Cuisine is the controlled vocabulary from the profile schema.
_CUISINES = list(get_args(Cuisine))

STRUCTURE_MAX_TOKENS = 900
PRICE_BATCH_SIZE = 20
PRICE_MAX_TOKENS = 900  # 20 ingredients x ~40 tokens of JSON each

_INGREDIENT: dict[str, Any] = {
    "type": "object",
    "properties": {
        "raw_text": {"type": "string"},
        "name": {"type": "string"},
        "qty": {"type": ["number", "null"]},
        "unit": {"type": ["string", "null"]},
        "prep_note": {"type": ["string", "null"]},
        "optional": {"type": "boolean"},
    },
    "required": ["raw_text", "name", "qty", "unit", "prep_note", "optional"],
    "additionalProperties": False,
}

STRUCTURE_RECIPE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "is_recipe": {"type": "boolean"},
        "is_recipe_complete": {"type": "boolean"},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "missing": {"type": "array", "items": {"type": "string"}},
        "title": {"type": "string"},
        "servings": {"type": ["integer", "null"]},
        "cook_minutes": {"type": ["integer", "null"]},
        "cuisine": {"type": "string", "enum": _CUISINES},
        "flavor_tags": {"type": "array", "items": {"type": "string"}},
        "texture_tags": {"type": "array", "items": {"type": "string"}},
        "yields_leftovers": {"type": "boolean"},
        "leftover_base_tag": {"type": ["string", "null"]},
        "consumes_leftover_tag": {"type": ["string", "null"]},
        "ingredients": {"type": "array", "items": _INGREDIENT},
        "steps": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "timer_seconds": {"type": ["integer", "null"]},
                },
                "required": ["text", "timer_seconds"],
                "additionalProperties": False,
            },
        },
    },
    "required": [
        "is_recipe",
        "is_recipe_complete",
        "confidence",
        "missing",
        "title",
        "servings",
        "cook_minutes",
        "cuisine",
        "flavor_tags",
        "texture_tags",
        "yields_leftovers",
        "leftover_base_tag",
        "consumes_leftover_tag",
        "ingredients",
        "steps",
    ],
    "additionalProperties": False,
}

PRICE_INGREDIENTS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "prices": {
            "type": "array",
            "maxItems": PRICE_BATCH_SIZE,
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "package_price_cents": {"type": "integer", "minimum": 0},
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                },
                "required": ["name", "package_price_cents", "confidence"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["prices"],
    "additionalProperties": False,
}
