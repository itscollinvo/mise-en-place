"""Ingredient canonicalization (SSD section 4.4, steps 1 and 2).

1. Exact match on a canonical name or alias (lowercased, with a simple singular fallback).
2. Trigram match: accept the top candidate when similarity >= 0.55 and it leads the runner-up
   by >= 0.1.

Anything else returns None and the caller keeps `raw_text`. LLM disambiguation (step 3) is a
later issue. The decision logic here is pure; the database lives behind `IngredientMatcher`.
"""

import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

MIN_SIMILARITY = 0.55
MIN_LEAD = 0.1
CANDIDATE_LIMIT = 5

MatchMethod = Literal["exact", "trigram"]


@dataclass(frozen=True)
class Candidate:
    ingredient_id: uuid.UUID
    score: float


@dataclass(frozen=True)
class Match:
    ingredient_id: uuid.UUID | None
    method: MatchMethod | None = None


UNMATCHED = Match(None)


class IngredientMatcher(Protocol):
    async def find_exact(self, keys: Sequence[str]) -> dict[str, uuid.UUID]:
        """Map each key that equals a canonical name or alias to its ingredient id.

        Ambiguous keys (an alias shared by several ingredients, with no name match) are omitted.
        """
        ...

    async def find_similar(self, name: str, limit: int = CANDIDATE_LIMIT) -> list[Candidate]:
        """Trigram candidates (`name % :q`), best first."""
        ...


_NON_WORD = re.compile(r"[^\w\s'-]")
_SPACES = re.compile(r"\s+")


def normalize(raw: str) -> str:
    """Lowercase, drop punctuation, collapse whitespace."""
    return _SPACES.sub(" ", _NON_WORD.sub(" ", raw.lower())).strip()


def singularize(name: str) -> str:
    """Naive singular for the last word. Good enough for lookup keys; never shown to users."""
    head, sep, last = name.rpartition(" ")
    if len(last) > 3 and last.endswith("ies"):
        last = last[:-3] + "y"
    elif len(last) > 3 and last.endswith(("oes", "ches", "shes", "sses", "xes")):
        last = last[:-2]
    elif len(last) > 2 and last.endswith("s") and not last.endswith(("ss", "us", "is")):
        last = last[:-1]
    return f"{head}{sep}{last}"


def lookup_keys(raw: str) -> list[str]:
    """Exact-match keys for a raw name, in priority order."""
    norm = normalize(raw)
    if not norm:
        return []
    return list(dict.fromkeys([norm, singularize(norm)]))


def decide_trigram(candidates: Sequence[Candidate]) -> Candidate | None:
    """Pure decision rule: top score >= 0.55 and a lead of >= 0.1 over the runner-up."""
    ranked = sorted(candidates, key=lambda c: c.score, reverse=True)
    if not ranked or ranked[0].score < MIN_SIMILARITY:
        return None
    if len(ranked) > 1 and ranked[0].score - ranked[1].score < MIN_LEAD - 1e-9:
        return None
    return ranked[0]


class Canonicalizer:
    def __init__(self, matcher: IngredientMatcher) -> None:
        self._matcher = matcher

    async def canonicalize(self, raw_names: Sequence[str]) -> list[Match]:
        """Resolve each raw name; the result is aligned with the input order."""
        keys_per_name = [lookup_keys(n) for n in raw_names]
        all_keys = list(dict.fromkeys(k for keys in keys_per_name for k in keys))
        exact = await self._matcher.find_exact(all_keys) if all_keys else {}

        results: list[Match] = []
        cache: dict[str, Match] = {}
        for keys in keys_per_name:
            if not keys:
                results.append(UNMATCHED)
                continue
            hit = next((exact[k] for k in keys if k in exact), None)
            if hit is not None:
                results.append(Match(hit, "exact"))
                continue
            query = keys[0]
            if query not in cache:
                best = decide_trigram(await self._matcher.find_similar(query))
                cache[query] = Match(best.ingredient_id, "trigram") if best else UNMATCHED
            results.append(cache[query])
        return results
