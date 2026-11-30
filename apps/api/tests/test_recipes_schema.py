import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from mise.recipes.cursor import Cursor, InvalidCursor, decode_cursor, encode_cursor
from mise.schemas.recipes import IngredientIn, RecipeCreate, RecipePatch, StepIn

VALID: dict[str, Any] = {
    "title": "Soup",
    "servings": 4,
    "ingredients": [{"raw_text": "water", "qty": 1, "unit": "cup"}],
    "steps": [{"text": "Boil"}],
}


def test_valid_create_defaults() -> None:
    r = RecipeCreate.model_validate(VALID)
    assert r.yields_leftovers is False
    assert r.flavor_tags == []
    assert r.ingredients[0].qty == Decimal("1.000")


@pytest.mark.parametrize("servings", [1, 24])
def test_servings_bounds_ok(servings: int) -> None:
    assert RecipeCreate.model_validate({**VALID, "servings": servings}).servings == servings


@pytest.mark.parametrize("servings", [0, 25, -3, 2.5, "x"])
def test_servings_bounds_rejected(servings: Any) -> None:
    with pytest.raises(ValidationError):
        RecipeCreate.model_validate({**VALID, "servings": servings})


@pytest.mark.parametrize("qty", [-0.001, -1, "nan", "inf", 10_000_000, "abc"])
def test_bad_quantities(qty: Any) -> None:
    with pytest.raises(ValidationError):
        IngredientIn.model_validate({"raw_text": "x", "qty": qty})


@pytest.mark.parametrize(
    ("qty", "expected"),
    [
        (0, "0.000"),
        ("0.5", "0.500"),
        (0.3333, "0.333"),
        ("1.0005", "1.001"),
        (9_999_999, "9999999.000"),
    ],
)
def test_good_quantities_are_rounded_to_three_places(qty: Any, expected: str) -> None:
    assert IngredientIn.model_validate({"raw_text": "x", "qty": qty}).qty == Decimal(expected)


def test_unit_is_free_text_trimmed() -> None:
    assert IngredientIn.model_validate({"raw_text": "x", "unit": "  splash "}).unit == "splash"
    with pytest.raises(ValidationError):
        IngredientIn.model_validate({"raw_text": "x", "unit": "y" * 33})


def test_raw_text_is_trimmed_and_required() -> None:
    assert IngredientIn.model_validate({"raw_text": "  salt "}).raw_text == "salt"
    with pytest.raises(ValidationError):
        IngredientIn.model_validate({"raw_text": "   "})
    with pytest.raises(ValidationError):
        IngredientIn.model_validate({})


@pytest.mark.parametrize("key", ["ingredients", "steps"])
def test_create_needs_at_least_one(key: str) -> None:
    with pytest.raises(ValidationError):
        RecipeCreate.model_validate({**VALID, key: []})


def test_step_timer_bounds() -> None:
    assert StepIn.model_validate({"text": "a", "timer_seconds": 0}).timer_seconds == 0
    with pytest.raises(ValidationError):
        StepIn.model_validate({"text": "a", "timer_seconds": -1})
    with pytest.raises(ValidationError):
        StepIn.model_validate({"text": ""})


def test_tags_deduped() -> None:
    r = RecipeCreate.model_validate({**VALID, "flavor_tags": ["spicy", "spicy", "sweet"]})
    assert r.flavor_tags == ["spicy", "sweet"]


def test_patch_tracks_which_fields_were_sent() -> None:
    p = RecipePatch.model_validate({"cuisine": None, "title": "T"})
    assert p.model_fields_set == {"cuisine", "title"}
    assert RecipePatch.model_validate({}).model_fields_set == set()


@pytest.mark.parametrize(
    "field", ["title", "ingredients", "steps", "flavor_tags", "yields_leftovers"]
)
def test_patch_rejects_null_for_required_fields(field: str) -> None:
    with pytest.raises(ValidationError):
        RecipePatch.model_validate({field: None})


def test_cursor_round_trip() -> None:
    cur = Cursor(datetime(2026, 1, 2, 3, 4, 5, 678901, tzinfo=UTC), uuid.uuid4())
    token = encode_cursor(cur)
    assert "=" not in token
    assert decode_cursor(token) == cur


@pytest.mark.parametrize("token", ["", "abc", "e30", "bm90LWpzb24"])
def test_cursor_rejects_garbage(token: str) -> None:
    with pytest.raises(InvalidCursor):
        decode_cursor(token)
