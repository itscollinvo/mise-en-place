"""Sample captions and the model answers recorded for them in tests/fixtures/llm/save_recipe.*.json.

Invented text, not real posts or user data. The fixtures were written by hand from `RESPONSES` to
match the current request; to replace them with real model answers see "Re-record the extraction
fixtures" in apps/api/README.md (tests/record_extraction_fixtures.py).
"""

from pathlib import Path
from typing import Any

SAMPLES: dict[str, dict[str, Any]] = {
    "tiktok": {
        "title": "garlic butter noodles in 10 min",
        "caption": (
            "Garlic butter noodles #pasta #quickdinner\n"
            "Ingredients\n"
            "8 oz spaghetti\n"
            "4 tbsp butter\n"
            "4 cloves garlic, minced\n"
            "1/2 cup parmesan\n"
            "Boil the noodles, melt the butter with garlic, toss with parmesan."
        ),
        "transcript": None,
    },
    "instagram": {
        "title": "Lemon chicken",
        "caption": (
            "Sheet pan lemon chicken for the week\n"
            "2 lb chicken thighs\n"
            "2 tbsp olive oil\n"
            "1 lemon, sliced\n"
            "3 cloves garlic\n"
            "Roast at 425F for 35 minutes."
        ),
        "transcript": None,
    },
    "facebook": {
        "title": "Easy banana pancakes",
        "caption": "Two ingredients: 2 ripe bananas and 2 eggs. Mash, mix, fry. Link in comments!",
        "transcript": None,
    },
    "youtube": {
        "title": "Creamy tomato soup",
        "caption": "My go to tomato soup. Full recipe in the video.",
        "transcript": (
            "today we are making tomato soup you need a can of crushed tomatoes about 28 ounces "
            "an onion two cups of vegetable stock and half a cup of cream simmer for twenty "
            "minutes then blend"
        ),
    },
}


def _ing(
    raw: str, name: str, qty: float | None, unit: str | None, prep: str | None = None
) -> dict[str, Any]:
    return {
        "raw_text": raw,
        "name": name,
        "qty": qty,
        "unit": unit,
        "prep_note": prep,
        "optional": False,
    }


def _recipe(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "is_recipe": True,
        "is_recipe_complete": True,
        "confidence": 0.9,
        "missing": [],
        "servings": 2,
        "cook_minutes": 15,
        "cuisine": "american",
        "flavor_tags": [],
        "texture_tags": [],
        "yields_leftovers": False,
        "leftover_servings": None,
        "leftover_base_tag": None,
        "consumes_leftover_tag": None,
    }
    return {**base, **kw}


RESPONSES: dict[str, dict[str, Any]] = {
    "tiktok": _recipe(
        title="Garlic Butter Noodles",
        servings=2,
        cook_minutes=10,
        cuisine="italian",
        flavor_tags=["garlicky", "savory"],
        texture_tags=["silky"],
        ingredients=[
            _ing("8 oz spaghetti", "spaghetti", 8, "oz"),
            _ing("4 tbsp butter", "butter", 4, "tbsp"),
            _ing("4 cloves garlic, minced", "garlic", 4, "clove", "minced"),
            _ing("1/2 cup parmesan", "parmesan", 0.5, "cup"),
        ],
        steps=[
            {"text": "Boil the noodles.", "timer_seconds": 600},
            {"text": "Melt the butter with the garlic.", "timer_seconds": None},
            {"text": "Toss with parmesan.", "timer_seconds": None},
        ],
    ),
    "instagram": _recipe(
        title="Sheet Pan Lemon Chicken",
        servings=6,
        cook_minutes=35,
        cuisine="mediterranean",
        yields_leftovers=True,
        leftover_servings=3,
        leftover_base_tag="roast_chicken",
        ingredients=[
            _ing("2 lb chicken thighs", "chicken thigh", 2, "lb"),
            _ing("2 tbsp olive oil", "olive oil", 2, "tbsp"),
            _ing("1 lemon, sliced", "lemon", 1, None, "sliced"),
            _ing("3 cloves garlic", "garlic", 3, "clove"),
        ],
        steps=[{"text": "Roast at 425F for 35 minutes.", "timer_seconds": 2100}],
    ),
    "facebook": _recipe(
        title="Banana Pancakes",
        confidence=0.5,
        is_recipe_complete=False,
        missing=["method details"],
        ingredients=[
            _ing("2 ripe bananas", "banana", 2, None),
            _ing("2 eggs", "egg", 2, None),
        ],
        steps=[{"text": "Mash, mix and fry.", "timer_seconds": None}],
    ),
    "youtube": _recipe(
        title="Creamy Tomato Soup",
        servings=4,
        cook_minutes=25,
        confidence=0.8,
        ingredients=[
            _ing("28 oz crushed tomatoes", "crushed tomatoes", 28, "oz"),
            _ing("1 onion", "onion", 1, None),
            _ing("2 cups vegetable stock", "vegetable stock", 2, "cup"),
            _ing("1/2 cup cream", "cream", 0.5, "cup"),
        ],
        steps=[
            {"text": "Simmer for twenty minutes.", "timer_seconds": 1200},
            {"text": "Blend.", "timer_seconds": None},
        ],
    ),
}

# The web fallback sample: the page is tests/fixtures/web/no_jsonld.html (no JSON-LD, so the model
# runs on its cleaned text). Recorded as tests/fixtures/llm/save_recipe.<hash>.json like the rest.
WEB_PAGE_PATH = Path(__file__).parent / "fixtures" / "web" / "no_jsonld.html"
WEB_RESPONSE: dict[str, Any] = _recipe(
    title="Grandma's Oat Pancakes",
    servings=4,
    cook_minutes=20,
    confidence=0.85,
    ingredients=[
        _ing("1 cup rolled oats", "rolled oats", 1, "cup"),
        _ing("1 cup milk", "milk", 1, "cup"),
        _ing("1 egg", "egg", 1, None),
        _ing("1 tbsp honey", "honey", 1, "tbsp"),
    ],
    steps=[
        {"text": "Blend the oats, milk, egg and honey.", "timer_seconds": None},
        {"text": "Cook spoonfuls on a hot pan for 2 minutes per side.", "timer_seconds": 120},
    ],
)
