"""Candidate pool rules and endpoint. No database: pure function plus in-memory fake repos."""

import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from mise.auth import current_user
from mise.db.planner_pool import PoolRepo, get_pool_repo
from mise.db.profiles import get_profile_repo
from mise.main import create_app
from mise.planner.diet import CatalogIngredient
from mise.planner.pool import PoolProfile, PoolRecipe, build_pool
from mise.schemas.profile import ProfileIn, ProfileOut

ME = uuid.UUID("11111111-1111-1111-1111-111111111111")
OTHER = uuid.UUID("22222222-2222-2222-2222-222222222222")


def _id(n: int) -> uuid.UUID:
    return uuid.UUID(int=n)


def _ing(n: int, name: str, category: str, *allergens: str) -> CatalogIngredient:
    return CatalogIngredient(_id(n), name, category, frozenset(allergens))


CHICKEN = _ing(1, "chicken breast", "meat_seafood")
SALMON = _ing(2, "salmon fillet", "meat_seafood", "fish")
SHRIMP = _ing(3, "shrimp", "meat_seafood", "shellfish")
TOFU = _ing(4, "tofu", "meat_seafood", "soy")
PEANUT = _ing(5, "peanut butter", "pantry_dry", "peanut")
FLOUR = _ing(6, "all purpose flour", "pantry_dry", "wheat")
MILK = _ing(7, "milk", "dairy_eggs", "milk")
EGG = _ing(8, "egg", "dairy_eggs", "egg")
RICE = _ing(9, "rice", "pantry_dry")
BACON = _ing(10, "bacon", "meat_seafood")
CARROT = _ing(11, "carrot", "produce")
FISH_SAUCE = _ing(12, "fish sauce", "condiments", "fish")
CATALOG = {i.id: i for i in [CHICKEN, SALMON, SHRIMP, TOFU, PEANUT, FLOUR, MILK, EGG, RICE, BACON]}
CATALOG |= {CARROT.id: CARROT, FISH_SAUCE.id: FISH_SAUCE}

_n = iter(range(1000, 10_000))


def recipe(
    *ings: CatalogIngredient | None,
    cook: int | None = 30,
    owner: uuid.UUID = ME,
) -> PoolRecipe:
    return PoolRecipe(_id(next(_n)), owner, cook, tuple(i.id if i else None for i in ings))


def profile(**kw: object) -> PoolProfile:
    return PoolProfile(user_id=ME, **kw)  # type: ignore[arg-type]


def reason_of(r: PoolRecipe, p: PoolProfile) -> str | None:
    return build_pool([r], p, CATALOG).excluded.get(r.id)


# --- allergies


def test_allergen_hit_is_excluded() -> None:
    r = recipe(RICE, PEANUT)
    assert reason_of(r, profile(allergies=frozenset({"peanut"}))) == "allergen"


def test_other_allergen_does_not_exclude() -> None:
    assert reason_of(recipe(RICE, PEANUT), profile(allergies=frozenset({"fish"}))) is None


def test_unmatched_line_with_allergies_is_excluded() -> None:
    r = recipe(RICE, None)
    assert reason_of(r, profile(allergies=frozenset({"peanut"}))) == "unmatched_with_allergies"


def test_unmatched_line_without_allergies_is_kept() -> None:
    assert reason_of(recipe(RICE, None), profile(allergies=frozenset())) is None


def test_ingredient_id_missing_from_catalog_counts_as_unmatched() -> None:
    r = PoolRecipe(_id(5000), ME, 10, (_id(424242),))
    assert reason_of(r, profile(allergies=frozenset({"egg"}))) == "unmatched_with_allergies"


def test_allergy_path_is_conservative_for_partly_matched_recipe() -> None:
    # Nothing matched is a nut: only the unknown line could hide one. Still excluded.
    r = recipe(RICE, CARROT, None)
    p = profile(allergies=frozenset({"tree_nut"}))
    result = build_pool([r], p, CATALOG)
    assert result.eligible == []
    assert result.excluded[r.id] == "unmatched_with_allergies"


def test_allergen_wins_over_unmatched() -> None:
    assert reason_of(recipe(PEANUT, None), profile(allergies=frozenset({"peanut"}))) == "allergen"


# --- diets


@pytest.mark.parametrize(
    ("diet", "bad", "ok"),
    [
        ("vegetarian", [CHICKEN, SALMON, SHRIMP, BACON, FISH_SAUCE], [TOFU, EGG, MILK, RICE]),
        ("pescatarian", [CHICKEN, BACON], [SALMON, SHRIMP, TOFU, EGG, MILK, FISH_SAUCE]),
        ("gluten_free", [FLOUR], [RICE, CHICKEN, MILK]),
        ("dairy_free", [MILK], [EGG, RICE, CHICKEN]),
        ("halal", [BACON], [CHICKEN, SALMON, SHRIMP]),
        ("kosher", [BACON, SHRIMP], [CHICKEN, SALMON, MILK]),
    ],
)
def test_diet_rules(diet: str, bad: list[CatalogIngredient], ok: list[CatalogIngredient]) -> None:
    p = profile(diet=frozenset({diet}))
    for ing in bad:
        assert reason_of(recipe(RICE, ing), p) == "diet", (diet, ing.name)
    for ing in ok:
        assert reason_of(recipe(RICE, ing), p) is None, (diet, ing.name)


def test_diet_ignores_unmatched_lines() -> None:
    assert reason_of(recipe(RICE, None), profile(diet=frozenset({"vegetarian"}))) is None


def test_multiple_diets_all_apply() -> None:
    p = profile(diet=frozenset({"vegetarian", "gluten_free"}))
    assert reason_of(recipe(FLOUR), p) == "diet"
    assert reason_of(recipe(RICE, TOFU), p) is None


def test_no_diet_allows_everything() -> None:
    assert reason_of(recipe(CHICKEN, BACON, FLOUR, MILK), profile()) is None


# --- dislikes, cook time, owner


def test_disliked_ingredient_is_excluded() -> None:
    p = profile(dislikes=frozenset({CARROT.id}))
    assert reason_of(recipe(RICE, CARROT), p) == "disliked"
    assert reason_of(recipe(RICE), p) is None


def test_disliked_applies_even_if_not_in_catalog() -> None:
    ghost = _id(777)
    r = PoolRecipe(_id(5001), ME, 10, (ghost,))
    assert reason_of(r, profile(dislikes=frozenset({ghost}))) == "disliked"


def test_too_long_is_excluded() -> None:
    p = profile(max_cook_minutes=30)
    assert reason_of(recipe(RICE, cook=31), p) == "too_long"
    assert reason_of(recipe(RICE, cook=30), p) is None


def test_unknown_cook_time_is_kept() -> None:
    assert reason_of(recipe(RICE, cook=None), profile(max_cook_minutes=10)) is None


def test_no_limit_keeps_long_recipes() -> None:
    assert reason_of(recipe(RICE, cook=600), profile()) is None


def test_other_users_recipe_is_not_owned() -> None:
    assert reason_of(recipe(RICE, owner=OTHER), profile()) == "not_owned"


def test_counts_and_eligible() -> None:
    p = profile(allergies=frozenset({"peanut"}), max_cook_minutes=30)
    good = recipe(RICE)
    rs = [
        good,
        recipe(PEANUT),
        recipe(None),
        recipe(RICE, cook=90),
        recipe(RICE, owner=OTHER),
    ]
    result = build_pool(rs, p, CATALOG)
    assert result.eligible == [good]
    assert result.counts() == {
        "allergen": 1,
        "unmatched_with_allergies": 1,
        "diet": 0,
        "disliked": 0,
        "too_long": 1,
        "not_owned": 1,
    }


# --- endpoint


class FakePoolRepo:
    """Holds every user's recipes; `load` must scope to the caller like the SQL repo."""

    def __init__(self, recipes: list[PoolRecipe]) -> None:
        self.recipes = recipes
        self.loaded_for: list[uuid.UUID] = []

    async def load(
        self, user_id: uuid.UUID
    ) -> tuple[list[PoolRecipe], dict[uuid.UUID, CatalogIngredient]]:
        self.loaded_for.append(user_id)
        return [r for r in self.recipes if r.user_id == user_id], CATALOG


class FakeProfileRepo:
    def __init__(self, data: ProfileIn | None) -> None:
        self.data = data

    async def get(self, user_id: uuid.UUID) -> ProfileOut | None:
        if self.data is None:
            return None
        now = datetime(2026, 1, 1, tzinfo=UTC)
        return ProfileOut(
            **self.data.model_dump(), id=user_id, onboarded_at=now, created_at=now, updated_at=now
        )

    async def upsert(self, user_id: uuid.UUID, data: ProfileIn) -> ProfileOut:
        raise AssertionError("pool endpoint must not write")


def make_client(repo: PoolRepo, profile_data: ProfileIn | None) -> TestClient:
    app = create_app()
    app.dependency_overrides[current_user] = lambda: str(ME)
    app.dependency_overrides[get_pool_repo] = lambda: repo
    app.dependency_overrides[get_profile_repo] = lambda: FakeProfileRepo(profile_data)
    return TestClient(app)


@pytest.fixture
def mine() -> list[PoolRecipe]:
    return [recipe(RICE), recipe(PEANUT), recipe(RICE, None)]


def test_endpoint_returns_eligible_and_counts(mine: list[PoolRecipe]) -> None:
    repo = FakePoolRepo([*mine, recipe(RICE, owner=OTHER)])
    client = make_client(repo, ProfileIn(allergies=["peanut"]))
    r = client.get("/v1/planner/pool")
    assert r.status_code == 200
    body = r.json()
    assert body["eligible_count"] == 1
    assert body["eligible_recipe_ids"] == [str(mine[0].id)]
    assert body["excluded"] == {
        "allergen": 1,
        "unmatched_with_allergies": 1,
        "diet": 0,
        "disliked": 0,
        "too_long": 0,
        "not_owned": 0,
    }
    assert repo.loaded_for == [ME]


def test_endpoint_never_returns_other_users_recipes(mine: list[PoolRecipe]) -> None:
    theirs = recipe(RICE, owner=OTHER)
    client = make_client(FakePoolRepo([*mine, theirs]), ProfileIn())
    ids = client.get("/v1/planner/pool").json()["eligible_recipe_ids"]
    assert str(theirs.id) not in ids
    assert len(ids) == 3


def test_endpoint_404_without_profile(mine: list[PoolRecipe]) -> None:
    client = make_client(FakePoolRepo(mine), None)
    assert client.get("/v1/planner/pool").status_code == 404


def test_endpoint_requires_auth() -> None:
    app = create_app()
    app.dependency_overrides[get_pool_repo] = lambda: FakePoolRepo([])
    app.dependency_overrides[get_profile_repo] = lambda: FakeProfileRepo(ProfileIn())
    assert TestClient(app).get("/v1/planner/pool").status_code in (401, 403)


def test_endpoint_does_not_log_sensitive_values(
    mine: list[PoolRecipe], capsys: pytest.CaptureFixture[str]
) -> None:
    client = make_client(FakePoolRepo(mine), ProfileIn(allergies=["peanut"], diet=["vegetarian"]))
    client.get("/v1/planner/pool")
    out = capsys.readouterr()
    text = out.out + out.err
    for needle in ("peanut", "vegetarian", "rice", "peanut butter"):
        assert needle not in text
