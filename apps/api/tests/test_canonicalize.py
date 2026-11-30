import asyncio
import uuid
from collections.abc import Sequence

import pytest

from mise.recipes.canonicalize import (
    Candidate,
    Canonicalizer,
    decide_trigram,
    lookup_keys,
    normalize,
    singularize,
)

ONION = uuid.UUID("00000000-0000-0000-0000-000000000001")
GARLIC = uuid.UUID("00000000-0000-0000-0000-000000000002")
TOMATO = uuid.UUID("00000000-0000-0000-0000-000000000003")


def c(score: float, n: int = 1) -> Candidate:
    return Candidate(uuid.UUID(int=n), score)


# --- trigram decision rule ---


def test_accepts_clear_winner() -> None:
    assert decide_trigram([c(0.8, 1), c(0.5, 2)]) == c(0.8, 1)


def test_accepts_single_candidate_at_threshold() -> None:
    assert decide_trigram([c(0.55)]) == c(0.55)


def test_rejects_below_threshold() -> None:
    assert decide_trigram([c(0.54)]) is None


def test_rejects_close_runner_up() -> None:
    assert decide_trigram([c(0.8, 1), c(0.75, 2)]) is None


def test_accepts_lead_of_exactly_point_one() -> None:
    assert decide_trigram([c(0.65, 1), c(0.55, 2)]) == c(0.65, 1)


def test_rejects_lead_just_under_point_one() -> None:
    assert decide_trigram([c(0.65, 1), c(0.551, 2)]) is None


def test_orders_candidates_itself() -> None:
    assert decide_trigram([c(0.3, 2), c(0.9, 1)]) == c(0.9, 1)


def test_no_candidates() -> None:
    assert decide_trigram([]) is None


# --- normalization ---


def test_normalize() -> None:
    assert normalize("  Yellow   ONION, ") == "yellow onion"
    assert normalize("jalapeño (diced)") == "jalapeño diced"


@pytest.mark.parametrize(
    ("word", "expected"),
    [
        ("onions", "onion"),
        ("tomatoes", "tomato"),
        ("berries", "berry"),
        ("peaches", "peach"),
        ("radishes", "radish"),
        ("hummus", "hummus"),
        ("asparagus", "asparagus"),
        ("cloves of garlic", "cloves of garlic"),
        ("red bell peppers", "red bell pepper"),
        ("oz", "oz"),
    ],
)
def test_singularize(word: str, expected: str) -> None:
    assert singularize(word) == expected


def test_lookup_keys() -> None:
    assert lookup_keys("Onions") == ["onions", "onion"]
    assert lookup_keys("garlic") == ["garlic"]
    assert lookup_keys(" ?! ") == []


# --- canonicalizer with a fake matcher ---


class FakeMatcher:
    def __init__(
        self,
        exact: dict[str, uuid.UUID] | None = None,
        similar: dict[str, list[Candidate]] | None = None,
    ) -> None:
        self.exact = exact or {}
        self.similar = similar or {}
        self.exact_calls: list[list[str]] = []
        self.similar_calls: list[str] = []

    async def find_exact(self, keys: Sequence[str]) -> dict[str, uuid.UUID]:
        self.exact_calls.append(list(keys))
        return {k: v for k, v in self.exact.items() if k in keys}

    async def find_similar(self, name: str, limit: int = 5) -> list[Candidate]:
        self.similar_calls.append(name)
        return self.similar.get(name, [])


def run(m: FakeMatcher, names: list[str]):  # type: ignore[no-untyped-def]
    return asyncio.run(Canonicalizer(m).canonicalize(names))


def test_exact_match_wins_without_trigram() -> None:
    m = FakeMatcher(exact={"onion": ONION})
    [r] = run(m, ["Onion"])
    assert (r.ingredient_id, r.method) == (ONION, "exact")
    assert m.similar_calls == []


def test_plural_falls_back_to_singular_key() -> None:
    m = FakeMatcher(exact={"onion": ONION})
    [r] = run(m, ["onions"])
    assert r.ingredient_id == ONION


def test_alias_is_just_another_exact_key() -> None:
    m = FakeMatcher(exact={"scallion": GARLIC})
    assert run(m, ["scallions"])[0].ingredient_id == GARLIC


def test_one_batched_exact_lookup() -> None:
    m = FakeMatcher(exact={"onion": ONION, "garlic": GARLIC})
    out = run(m, ["onion", "garlic", "onions"])
    assert [r.ingredient_id for r in out] == [ONION, GARLIC, ONION]
    assert len(m.exact_calls) == 1


def test_trigram_used_when_no_exact() -> None:
    m = FakeMatcher(similar={"tomatos": [Candidate(TOMATO, 0.7), Candidate(ONION, 0.2)]})
    [r] = run(m, ["tomatos"])
    assert (r.ingredient_id, r.method) == (TOMATO, "trigram")


def test_unmatched_when_trigram_is_ambiguous() -> None:
    m = FakeMatcher(similar={"pepper": [Candidate(TOMATO, 0.6), Candidate(ONION, 0.58)]})
    [r] = run(m, ["pepper"])
    assert r.ingredient_id is None
    assert r.method is None


def test_unmatched_when_nothing_close() -> None:
    [r] = run(FakeMatcher(), ["dragon fruit foam"])
    assert r.ingredient_id is None


def test_blank_name_is_unmatched_and_not_queried() -> None:
    m = FakeMatcher()
    [r] = run(m, ["  !!  "])
    assert r.ingredient_id is None
    assert m.exact_calls == [] and m.similar_calls == []


def test_results_align_with_input_order() -> None:
    m = FakeMatcher(exact={"garlic": GARLIC})
    out = run(m, ["mystery", "garlic", ""])
    assert [r.ingredient_id for r in out] == [None, GARLIC, None]


def test_same_unmatched_name_is_queried_once() -> None:
    m = FakeMatcher()
    run(m, ["mystery", "Mystery"])
    assert m.similar_calls == ["mystery"]


def test_empty_input() -> None:
    m = FakeMatcher()
    assert run(m, []) == []
    assert m.exact_calls == []
