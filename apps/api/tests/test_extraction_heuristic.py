import pytest

from mise.extraction.heuristic import (
    has_ingredients_header,
    quantity_line_count,
    text_is_sufficient,
)

THREE_LINES = "2 cups flour\n1.5 lb chicken\n3 cloves garlic\nbake it"


def test_three_quantity_lines_pass() -> None:
    assert quantity_line_count(THREE_LINES) == 3
    assert text_is_sufficient(THREE_LINES)


def test_two_quantity_lines_fail() -> None:
    assert not text_is_sufficient("2 cups flour\n1 tbsp sugar\nmix and bake")


def test_quantity_must_be_a_line_each() -> None:
    # Three matches on one line count once.
    assert not text_is_sufficient("2 cups flour, 1 tbsp sugar, 3 tsp salt")


@pytest.mark.parametrize(
    "text",
    [
        "Ingredients:\nchicken, rice",
        "## Ingredients\n- rice",
        "🧂 INGREDIENTS - salt",
        "ingredient\nx",
    ],
)
def test_ingredients_header_passes(text: str) -> None:
    assert has_ingredients_header(text)
    assert text_is_sufficient(text)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "so good you have to try this #fyp",
        "Two ingredients: bananas and eggs",
        "no ingredients needed? the ingredients are secret",
        "Cooked for 20 minutes at 400 degrees",
        "I ate 3 grapes",
    ],
)
def test_thin_text_fails(text: str) -> None:
    assert not text_is_sufficient(text)


@pytest.mark.parametrize(
    "line",
    [
        "1/2 cup parmesan",
        "8oz spaghetti",
        "250 g flour",
        "2 Tbsp butter",
        "½ tsp salt",
        "1,5 kg rice",
    ],
)
def test_quantity_unit_forms(line: str) -> None:
    assert quantity_line_count(line) == 1
