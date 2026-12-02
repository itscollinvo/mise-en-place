"""Request/response JSON schemas and call settings for the LLM calls (SSD 4.3, 5.2, 9)."""

from typing import Any, get_args

from mise.schemas.profile import Cuisine

# Cuisine is the controlled vocabulary from the profile schema.
_CUISINES = list(get_args(Cuisine))

STRUCTURE_MAX_TOKENS = 900
PRICE_BATCH_SIZE = 20
PRICE_MAX_TOKENS = 900  # 20 ingredients x ~40 tokens of JSON each

# AI fill (SSD 6.1): 6 to 10 whole recipes in one call. 10 recipes x ~350 tokens of JSON each.
AI_FILL_MIN = 6
AI_FILL_MAX = 10
AI_FILL_MAX_TOKENS = 4000
AI_FILL_TIMEOUT_SECONDS = 300.0  # unbenchmarked: a 3B model on CPU may need more (SSD 13)
FLAVOR_TAGS = ["spicy", "savory", "sweet", "tangy", "smoky", "herby", "umami", "rich", "fresh"]
TEXTURE_TAGS = ["crispy", "creamy", "crunchy", "tender", "saucy", "chewy", "soupy", "charred"]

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

_AI_INGREDIENT: dict[str, Any] = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "minLength": 1, "maxLength": 60},
        "qty": {"type": ["number", "null"], "minimum": 0, "maximum": 9999999},
        "unit": {"type": ["string", "null"], "maxLength": 32},
        "optional": {"type": "boolean"},
    },
    "required": ["name", "qty", "unit", "optional"],
    "additionalProperties": False,
}

_AI_RECIPE: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string", "minLength": 1, "maxLength": 120},
        "servings": {"type": "integer", "minimum": 1, "maximum": 12},
        "cook_minutes": {"type": "integer", "minimum": 5, "maximum": 240},
        "cuisine": {"type": "string", "enum": _CUISINES},
        "flavor_tags": {
            "type": "array",
            "maxItems": 3,
            "items": {"type": "string", "enum": FLAVOR_TAGS},
        },
        "texture_tags": {
            "type": "array",
            "maxItems": 3,
            "items": {"type": "string", "enum": TEXTURE_TAGS},
        },
        "yields_leftovers": {"type": "boolean"},
        "leftover_servings": {"type": ["integer", "null"], "minimum": 1, "maximum": 24},
        "leftover_base_tag": {"type": ["string", "null"], "maxLength": 40},
        "consumes_leftover_tag": {"type": ["string", "null"], "maxLength": 40},
        "ingredients": {"type": "array", "minItems": 2, "maxItems": 14, "items": _AI_INGREDIENT},
        "steps": {
            "type": "array",
            "minItems": 1,
            "maxItems": 8,
            "items": {
                "type": "object",
                "properties": {"text": {"type": "string", "minLength": 1, "maxLength": 300}},
                "required": ["text"],
                "additionalProperties": False,
            },
        },
    },
    "required": [
        "title",
        "servings",
        "cook_minutes",
        "cuisine",
        "flavor_tags",
        "texture_tags",
        "yields_leftovers",
        "leftover_servings",
        "leftover_base_tag",
        "consumes_leftover_tag",
        "ingredients",
        "steps",
    ],
    "additionalProperties": False,
}

PROPOSE_RECIPES_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "recipes": {
            "type": "array",
            "minItems": AI_FILL_MIN,
            "maxItems": AI_FILL_MAX,
            "items": _AI_RECIPE,
        }
    },
    "required": ["recipes"],
    "additionalProperties": False,
}

# Plan notes (SSD 6.5): up to three leftover notes plus a short explanation.
# The SSD said 300 tokens; 400 leaves room for three two-sentence notes and 120 words.
PLAN_NOTES_MAX_TOKENS = 400
PLAN_NOTES_TIMEOUT_SECONDS = 60.0
PLAN_NOTES_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "notes": {
            "type": "array",
            "maxItems": 3,
            "items": {
                "type": "object",
                "properties": {
                    "day": {"type": "integer", "minimum": 1, "maximum": 6},
                    "note": {"type": "string", "minLength": 1, "maxLength": 240},
                },
                "required": ["day", "note"],
                "additionalProperties": False,
            },
        },
        "explanation": {"type": "string", "minLength": 1, "maxLength": 900},
    },
    "required": ["notes", "explanation"],
    "additionalProperties": False,
}
