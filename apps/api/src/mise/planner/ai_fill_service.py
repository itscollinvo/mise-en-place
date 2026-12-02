"""AI fill, orchestration (SSD 6.1): one model call, canonicalize, screen, save the survivors.

Intended call sequence for the plan job (JYR-32, not built here):

1. Build the pool. If `ai_fill.needs_ai_fill(pool, recipes)`, call `ai_fill(...)` and merge
   `AiFillResult.pool_entries` into the pool (they already passed the hard filter).
2. Solve. If the solution has `retry_with_ai_fill` (relaxation ladder step 4), call `ai_fill`
   again with a context built with `cheap=True`, merge, and re-solve with
   `allow_ai_fill_retry=False`.

Model trouble does not raise: an LLM failure is reported in `AiFillResult.failure` with
nothing saved, so the plan can carry on with the library it has. Any other error (matcher,
catalog or repo, for example a database error) propagates, and then the caller must roll back its
transaction: recipes saved before the error are not committed. Nothing here commits; the caller
owns the transaction. Titles, ingredient names, allergies and diet are never logged.
"""

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol

from mise.db.recipes import RecipeRepo, RecipeSource, ResolvedIngredient
from mise.llm.client import LLMClient
from mise.llm.errors import (
    LLMBudgetExceeded,
    LLMFixtureMissing,
    LLMSchemaError,
    LLMTimeout,
    LLMUnavailable,
)
from mise.llm.schemas import AI_FILL_MAX_TOKENS, AI_FILL_TIMEOUT_SECONDS, PROPOSE_RECIPES_SCHEMA
from mise.log import get_logger
from mise.planner.ai_fill import (
    CALL_NAME,
    SYSTEM_PROMPT,
    AiFillContext,
    DropReason,
    build_user_message,
    parse_proposals,
    screen,
)
from mise.planner.diet import CatalogIngredient
from mise.planner.pool import PoolProfile, PoolRecipe
from mise.recipes.canonicalize import Canonicalizer, IngredientMatcher
from mise.schemas.recipes import RecipeOut

log = get_logger("mise.planner")

AiFillFailure = Literal["llm_budget_exceeded", "llm_unavailable", "llm_invalid_output"]


class CatalogLoader(Protocol):
    async def catalog(self, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, CatalogIngredient]: ...


@dataclass(frozen=True)
class AiFillResult:
    saved: list[RecipeOut] = field(default_factory=list)
    pool_entries: list[PoolRecipe] = field(default_factory=list)
    proposed: int = 0
    dropped: dict[DropReason, int] = field(default_factory=dict)
    failure: AiFillFailure | None = None


def _failure(kind: AiFillFailure) -> AiFillResult:
    log.warning("ai_fill_failed", reason=kind)
    return AiFillResult(failure=kind)


async def ai_fill(
    *,
    user_id: uuid.UUID,
    ctx: AiFillContext,
    profile: PoolProfile,
    existing_titles: Iterable[str],
    llm: LLMClient,
    matcher: IngredientMatcher,
    catalog: CatalogLoader,
    repo: RecipeRepo,
) -> AiFillResult:
    """Ask the model for recipes, keep only those that pass the hard filter, save them as
    `source_type='ai'`. `existing_titles` is every title the user owns (duplicates are dropped)."""
    try:
        result = await llm.call(
            name=CALL_NAME,
            user_id=user_id,
            system=SYSTEM_PROMPT,
            user=build_user_message(ctx),
            schema=PROPOSE_RECIPES_SCHEMA,
            max_tokens=AI_FILL_MAX_TOKENS,
            timeout=AI_FILL_TIMEOUT_SECONDS,
        )
    except LLMBudgetExceeded:
        return _failure("llm_budget_exceeded")
    except (LLMUnavailable, LLMTimeout, LLMFixtureMissing):
        return _failure("llm_unavailable")
    except LLMSchemaError:
        return _failure("llm_invalid_output")

    proposals, dropped = parse_proposals(result.data)
    proposed = len(proposals) + sum(dropped.values())

    flat = [name for p in proposals for name in p.names]
    flat_matches = await Canonicalizer(matcher).canonicalize(flat) if flat else []
    matches: list[list[uuid.UUID | None]] = []
    offset = 0
    for p in proposals:
        chunk = flat_matches[offset : offset + len(p.names)]
        matches.append([m.ingredient_id for m in chunk])
        offset += len(p.names)

    matched_ids = {i for ids in matches for i in ids if i is not None}
    catalog_rows = await catalog.catalog(matched_ids) if matched_ids else {}

    survivors, screened = screen(
        proposals, matches, profile, catalog_rows, existing_titles, ctx.avoid_cuisines
    )
    for reason, n in screened.items():
        dropped[reason] = dropped.get(reason, 0) + n

    saved: list[RecipeOut] = []
    for proposal, ids in survivors:
        resolved: Sequence[ResolvedIngredient] = [
            ResolvedIngredient(item, ingredient_id)
            for item, ingredient_id in zip(proposal.recipe.ingredients, ids, strict=True)
        ]
        saved.append(
            await repo.create(
                user_id, proposal.recipe, list(resolved), source=RecipeSource(source_type="ai")
            )
        )
    pool_entries = [
        PoolRecipe(r.id, user_id, r.cook_minutes, tuple(i.ingredient_id for i in r.ingredients))
        for r in saved
    ]
    log.info(
        "ai_fill_done",
        cheap=ctx.cheap,
        proposed=proposed,
        saved=len(saved),
        dropped=dict(sorted(dropped.items())),
    )
    return AiFillResult(saved, pool_entries, proposed, dropped)
