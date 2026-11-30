"""Recipe endpoints. Ownership is enforced on every path: the owner id always comes from the
verified JWT, and a recipe that is not the caller's is a 404 (never 403) so existence is not
leaked. Ingredient names are never logged (allergy-relevant); only counts are."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from mise.auth import current_user
from mise.db.ingredients import get_ingredient_matcher
from mise.db.recipes import RecipeInUse, RecipeRepo, ResolvedIngredient, get_recipe_repo
from mise.errors import ApiError
from mise.log import get_logger
from mise.recipes.canonicalize import Canonicalizer, IngredientMatcher, normalize
from mise.recipes.cursor import Cursor, InvalidCursor, decode_cursor, encode_cursor
from mise.recipes.scale import scale_qty
from mise.schemas.recipes import (
    IngredientIn,
    RecipeCreate,
    RecipeList,
    RecipeOut,
    RecipePatch,
    Servings,
    SourceType,
)

router = APIRouter(prefix="/v1", tags=["recipes"])
log = get_logger("mise.recipes")

DEFAULT_LIMIT = 20
MAX_LIMIT = 100

UserId = Annotated[str, Depends(current_user)]
Repo = Annotated[RecipeRepo, Depends(get_recipe_repo)]
Matcher = Annotated[IngredientMatcher, Depends(get_ingredient_matcher)]


def _uid(user_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(user_id)
    except ValueError:
        raise ApiError(401, "unauthorized", "Invalid token subject") from None


def _not_found() -> ApiError:
    return ApiError(404, "not_found", "Recipe not found")


async def _resolve(
    matcher: IngredientMatcher,
    items: list[IngredientIn],
    previous: RecipeOut | None = None,
) -> list[ResolvedIngredient]:
    """Canonicalize ingredient lines. A line of an existing recipe whose name did not change
    keeps its earlier match (PATCH re-canonicalizes only changed names)."""
    known = {i.id: i for i in previous.ingredients} if previous else {}
    resolved: list[ResolvedIngredient | None] = [None] * len(items)
    pending: list[int] = []
    for idx, item in enumerate(items):
        prev = known.get(item.id) if item.id else None
        if prev and prev.raw_text and normalize(prev.raw_text) == normalize(item.raw_text):
            resolved[idx] = ResolvedIngredient(item, prev.ingredient_id)
        else:
            pending.append(idx)
    matches = await Canonicalizer(matcher).canonicalize([items[i].raw_text for i in pending])
    for idx, match in zip(pending, matches, strict=True):
        resolved[idx] = ResolvedIngredient(items[idx], match.ingredient_id)
    return [r for r in resolved if r is not None]


def _unmatched(recipe: RecipeOut) -> int:
    return sum(1 for i in recipe.ingredients if i.match_status == "unmatched")


@router.get("/recipes", operation_id="listRecipes")
async def list_recipes(
    user_id: UserId,
    repo: Repo,
    cuisine: Annotated[str | None, Query(max_length=50)] = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    source_type: SourceType | None = None,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> RecipeList:
    after: Cursor | None = None
    if cursor:
        try:
            after = decode_cursor(cursor)
        except InvalidCursor:
            raise ApiError(400, "bad_request", "Invalid cursor") from None
    rows = await repo.list_page(
        _uid(user_id), limit=limit + 1, after=after, cuisine=cuisine, q=q, source_type=source_type
    )
    page = rows[:limit]
    more = len(rows) > limit
    next_cursor = encode_cursor(Cursor(page[-1].created_at, page[-1].id)) if more else None
    return RecipeList(items=page, next_cursor=next_cursor)


@router.post("/recipes", operation_id="createRecipe", status_code=201)
async def create_recipe(
    body: RecipeCreate, user_id: UserId, repo: Repo, matcher: Matcher
) -> RecipeOut:
    resolved = await _resolve(matcher, body.ingredients)
    recipe = await repo.create(_uid(user_id), body, resolved)
    log.info(
        "recipe_created",
        recipe_id=str(recipe.id),
        ingredient_count=len(recipe.ingredients),
        unmatched_count=_unmatched(recipe),
    )
    return recipe


@router.get("/recipes/{recipe_id}", operation_id="getRecipe")
async def get_recipe(
    recipe_id: uuid.UUID,
    user_id: UserId,
    repo: Repo,
    servings: Annotated[
        Servings | None,
        Query(description="Return quantities scaled to this many servings (not saved)."),
    ] = None,
) -> RecipeOut:
    recipe = await repo.get(_uid(user_id), recipe_id)
    if recipe is None:
        raise _not_found()
    if servings is None:
        return recipe
    base = recipe.servings
    if base is None:
        raise ApiError(422, "cannot_scale", "This recipe has no servings to scale from")
    scaled = [
        i.model_copy(update={"qty": scale_qty(i.qty, base, servings)}) for i in recipe.ingredients
    ]
    return recipe.model_copy(
        update={"servings": servings, "scaled_from_servings": base, "ingredients": scaled}
    )


@router.patch("/recipes/{recipe_id}", operation_id="updateRecipe")
async def update_recipe(
    recipe_id: uuid.UUID, body: RecipePatch, user_id: UserId, repo: Repo, matcher: Matcher
) -> RecipeOut:
    uid = _uid(user_id)
    current = await repo.get(uid, recipe_id)
    if current is None:
        raise _not_found()
    resolved = await _resolve(matcher, body.ingredients, current) if body.ingredients else None
    updated = await repo.update(uid, recipe_id, body, resolved)
    if updated is None:
        raise _not_found()
    log.info("recipe_updated", recipe_id=str(recipe_id), unmatched_count=_unmatched(updated))
    return updated


@router.delete("/recipes/{recipe_id}", operation_id="deleteRecipe", status_code=204)
async def delete_recipe(recipe_id: uuid.UUID, user_id: UserId, repo: Repo) -> Response:
    try:
        deleted = await repo.delete(_uid(user_id), recipe_id)
    except RecipeInUse:
        raise ApiError(409, "conflict", "Recipe is used in a meal plan") from None
    if not deleted:
        raise _not_found()
    log.info("recipe_deleted", recipe_id=str(recipe_id))
    return Response(status_code=204)
