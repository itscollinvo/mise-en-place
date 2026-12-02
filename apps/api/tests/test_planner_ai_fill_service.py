"""AI fill service: fake LLM, matcher, catalog and repo. No network, no database."""

import asyncio
import json
import uuid
from typing import Any

import pytest
import structlog.testing

from mise.config import Settings
from mise.db.recipes import RecipeSource, ResolvedIngredient
from mise.llm.client import LLMClient, LLMResult, build_payload, fixture_path, request_hash
from mise.llm.errors import (
    LLMBudgetExceeded,
    LLMFixtureMissing,
    LLMSchemaError,
    LLMTimeout,
    LLMUnavailable,
)
from mise.llm.schemas import AI_FILL_MAX_TOKENS, PROPOSE_RECIPES_SCHEMA
from mise.planner.ai_fill import CALL_NAME, SYSTEM_PROMPT, AiFillContext, build_user_message
from mise.planner.ai_fill_service import AiFillResult, ai_fill
from mise.planner.diet import CatalogIngredient
from mise.planner.pool import PoolProfile
from mise.schemas.recipes import RecipeCreate
from recipe_fakes import DEFAULT_SOURCE, FakeCatalogLoader, FakeMatcher, FakeRecipeRepo
from test_planner_ai_fill import CATALOG, CHICKEN, PEANUT, raw_recipe

ME = uuid.UUID("11111111-1111-1111-1111-111111111111")
EXACT = {"rice": uuid.UUID(int=1), "carrot": uuid.UUID(int=4), "salt": uuid.uuid4()}
EXACT_ALL = EXACT | {"peanut butter": PEANUT.id, "chicken breast": CHICKEN.id}
SALT = CatalogIngredient(EXACT["salt"], "salt", "pantry_dry", frozenset())
LOADER_ROWS = CATALOG | {SALT.id: SALT}


class FakeLLM:
    def __init__(self, data: dict[str, Any] | Exception) -> None:
        self.data = data
        self.calls: list[dict[str, Any]] = []

    async def call(self, **kwargs: Any) -> LLMResult:
        self.calls.append(kwargs)
        if isinstance(self.data, Exception):
            raise self.data
        return LLMResult(self.data, 100, 200)


class SpyRepo(FakeRecipeRepo):
    def __init__(self) -> None:
        super().__init__()
        self.created: list[tuple[RecipeCreate, RecipeSource]] = []

    async def create(
        self,
        user_id: uuid.UUID,
        data: RecipeCreate,
        ingredients: list[ResolvedIngredient],
        *,
        source: RecipeSource = DEFAULT_SOURCE,
    ) -> Any:
        self.created.append((data, source))
        return await super().create(user_id, data, ingredients, source=source)


def ctx(**over: Any) -> AiFillContext:
    base: dict[str, Any] = {
        "household_size": 2,
        "budget_per_serving_cents": 800,
        "allergies": frozenset(),
        "diet": frozenset(),
        "max_cook_minutes": None,
        "liked_cuisines": frozenset(),
        "avoid_cuisines": frozenset(),
        "cuisine_counts": {},
        "texture_counts": {},
        "pantry_names": (),
        "leftover_producer_tags": frozenset(),
        "existing_titles": (),
    }
    return AiFillContext(**(base | over))


def lines(*names: str) -> list[dict[str, Any]]:
    return [{"name": n, "qty": 1, "unit": None, "optional": False} for n in names]


def batch() -> dict[str, Any]:
    recipes = [raw_recipe(f"Safe {i}", ingredients=lines("rice", "carrot")) for i in range(4)]
    recipes.append(raw_recipe("Nutty", ingredients=lines("rice", "peanut butter")))
    recipes.append(raw_recipe("Meaty", ingredients=lines("rice", "chicken breast")))
    return {"recipes": recipes}


def run(
    llm: Any,
    repo: SpyRepo,
    profile: PoolProfile,
    context: AiFillContext | None = None,
    titles: list[str] | None = None,
    avoid: frozenset[str] = frozenset(),
) -> AiFillResult:
    return asyncio.run(
        ai_fill(
            user_id=ME,
            ctx=context or ctx(avoid_cuisines=avoid),
            profile=profile,
            existing_titles=titles or [],
            llm=llm,
            matcher=FakeMatcher(EXACT_ALL),
            catalog=FakeCatalogLoader(LOADER_ROWS),
            repo=repo,
        )
    )


def test_happy_path_saves_only_safe_recipes_as_ai() -> None:
    repo = SpyRepo()
    profile = PoolProfile(ME, allergies=frozenset({"peanut"}), diet=frozenset({"vegetarian"}))
    result = run(FakeLLM(batch()), repo, profile)
    assert result.failure is None
    assert result.proposed == 6
    assert len(result.saved) == 4
    assert result.dropped == {"allergen": 1, "diet": 1}
    assert all(r.source_type == "ai" for r in result.saved)
    assert all(src.source_type == "ai" for _, src in repo.created)
    assert {e.id for e in result.pool_entries} == {r.id for r in result.saved}
    assert all(
        e.ingredient_ids == tuple(i.ingredient_id for i in r.ingredients)
        for e, r in zip(result.pool_entries, result.saved, strict=True)
    )


def test_unsafe_proposals_never_reach_the_repo() -> None:
    repo = SpyRepo()
    profile = PoolProfile(ME, allergies=frozenset({"peanut"}), diet=frozenset({"vegetarian"}))
    run(FakeLLM(batch()), repo, profile)
    saved_titles = {d.title for d, _ in repo.created}
    assert "Nutty" not in saved_titles and "Meaty" not in saved_titles


def test_nothing_saved_when_all_unsafe() -> None:
    repo = SpyRepo()
    data: dict[str, Any] = {}
    data["recipes"] = [
        raw_recipe(f"Nut {i}", ingredients=lines("peanut butter", "rice")) for i in range(6)
    ]
    result = run(FakeLLM(data), repo, PoolProfile(ME, allergies=frozenset({"peanut"})))
    assert repo.created == [] and result.saved == [] and result.dropped == {"allergen": 6}


def test_call_arguments() -> None:
    llm = FakeLLM(batch())
    context = ctx(cheap=True)
    run(llm, SpyRepo(), PoolProfile(ME))
    run(llm, SpyRepo(), PoolProfile(ME), context)
    call = llm.calls[1]
    assert call["name"] == CALL_NAME == "propose_recipes"
    assert call["user_id"] == ME
    assert call["system"] == SYSTEM_PROMPT
    assert call["user"] == build_user_message(context)
    assert call["schema"] is PROPOSE_RECIPES_SCHEMA
    assert call["max_tokens"] == AI_FILL_MAX_TOKENS
    assert call["timeout"] == 300.0


def test_library_duplicates_are_dropped() -> None:
    repo = SpyRepo()
    result = run(FakeLLM(batch()), repo, PoolProfile(ME), titles=["safe 0", "NUTTY"])
    assert result.dropped == {"duplicate": 2}
    assert len(result.saved) == 4


@pytest.mark.parametrize(
    "exc,expected",
    [
        (LLMBudgetExceeded("cap"), "llm_budget_exceeded"),
        (LLMUnavailable("down"), "llm_unavailable"),
        (LLMTimeout("slow"), "llm_unavailable"),
        (LLMFixtureMissing("none"), "llm_unavailable"),
        (LLMSchemaError("bad"), "llm_invalid_output"),
    ],
)
def test_llm_failures_are_non_fatal(exc: Exception, expected: str) -> None:
    repo = SpyRepo()
    result = run(FakeLLM(exc), repo, PoolProfile(ME))
    assert result.failure == expected
    assert result.saved == [] and result.pool_entries == [] and repo.created == []


def test_logs_hold_counts_only() -> None:
    profile = PoolProfile(ME, allergies=frozenset({"peanut"}))
    with structlog.testing.capture_logs() as logs:
        run(FakeLLM(batch()), SpyRepo(), profile)
    text = repr(logs).lower()
    for secret in ("peanut butter", "safe 0", "nutty", "carrot", "chicken"):
        assert secret not in text
    done = next(entry for entry in logs if entry["event"] == "ai_fill_done")
    assert done["proposed"] == 6 and done["saved"] == 5


def test_fixture_mode_round_trip(tmp_path: Any) -> None:
    context = ctx()
    payload = build_payload(
        system=SYSTEM_PROMPT,
        user=build_user_message(context),
        schema=PROPOSE_RECIPES_SCHEMA,
        schema_name=CALL_NAME,
        max_tokens=AI_FILL_MAX_TOKENS,
    )
    path = fixture_path(tmp_path, CALL_NAME, request_hash(payload))
    path.write_text(json.dumps({"response": batch(), "usage": {}}), encoding="utf-8")
    client = LLMClient(Settings(_env_file=None, LLM_MODE="fixture"), fixture_dir=tmp_path)  # type: ignore[call-arg]
    result = run(client, SpyRepo(), PoolProfile(ME), context)
    assert result.failure is None and len(result.saved) == 6


def test_fixture_mode_missing_fixture_is_a_failure(tmp_path: Any) -> None:
    client = LLMClient(Settings(_env_file=None, LLM_MODE="fixture"), fixture_dir=tmp_path)  # type: ignore[call-arg]
    result = run(client, SpyRepo(), PoolProfile(ME))
    assert result.failure == "llm_unavailable"


def test_vegetarian_without_allergies_drops_unmatched_line() -> None:
    repo = SpyRepo()
    data = {
        "recipes": [
            raw_recipe(f"Soup {i}", ingredients=lines("rice", "chicken stock")) for i in range(6)
        ]
    }
    result = run(FakeLLM(data), repo, PoolProfile(ME, diet=frozenset({"vegetarian"})))
    assert repo.created == [] and result.saved == []
    assert result.dropped == {"unmatched_with_diet": 6}


def test_avoided_cuisine_is_dropped() -> None:
    repo = SpyRepo()
    recipes = [raw_recipe(f"Thai {i}", ingredients=lines("rice", "carrot")) for i in range(3)]
    recipes += [
        raw_recipe(f"Greek {i}", cuisine="greek", ingredients=lines("rice", "carrot"))
        for i in range(3)
    ]
    result = run(FakeLLM({"recipes": recipes}), repo, PoolProfile(ME), avoid=frozenset({"THAI"}))
    assert result.dropped == {"avoided_cuisine": 3}
    assert {d.title for d, _ in repo.created} == {f"Greek {i}" for i in range(3)}


def test_ingredient_ids_stay_aligned_after_earlier_drops() -> None:
    repo = SpyRepo()
    bad = raw_recipe("Bad", ingredients=lines("rice", "carrot"))
    bad["ingredients"][0]["qty"] = -1  # invalid for RecipeCreate
    recipes = [
        bad,
        raw_recipe("Dup", ingredients=lines("chicken breast", "salt")),
        raw_recipe("dup", ingredients=lines("peanut butter", "salt")),
        raw_recipe("Good", ingredients=lines("carrot", "rice", "salt")),
        *[raw_recipe(f"Pad {i}", ingredients=lines("rice", "carrot")) for i in range(2)],
    ]
    result = run(FakeLLM({"recipes": recipes}), repo, PoolProfile(ME))
    assert result.dropped == {"invalid": 1, "duplicate": 1}
    good = next(r for r in result.saved if r.title == "Good")
    assert [i.ingredient_id for i in good.ingredients] == [
        EXACT["carrot"],
        EXACT["rice"],
        EXACT["salt"],
    ]
    dup = next(r for r in result.saved if r.title == "Dup")
    assert [i.ingredient_id for i in dup.ingredients] == [CHICKEN.id, EXACT["salt"]]
