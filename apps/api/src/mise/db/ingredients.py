"""Read-only access to the canonical ingredient catalog for canonicalization (SSD 4.4)."""

import uuid
from collections.abc import Sequence
from typing import Annotated

from fastapi import Depends
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from mise.db.models import Ingredient
from mise.db.session import get_session
from mise.recipes.canonicalize import CANDIDATE_LIMIT, Candidate, IngredientMatcher

# pg_trgm lives in the `extensions` schema (0001_init.sql), so the `%` operator and
# similarity() are schema-qualified in case the connection's search_path does not include it.
_SIMILAR_SQL = text(
    """
    select id, extensions.similarity(name, :q) as s
    from public.ingredients
    where name operator(extensions.%) :q
    order by s desc, name
    limit :n
    """
)


class SqlIngredientMatcher:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find_exact(self, keys: Sequence[str]) -> dict[str, uuid.UUID]:
        wanted = set(keys)
        if not wanted:
            return {}
        rows = await self._session.execute(
            select(Ingredient.id, Ingredient.name, Ingredient.aliases).where(
                Ingredient.name.in_(wanted) | Ingredient.aliases.overlap(list(wanted))
            )
        )
        by_name: dict[str, uuid.UUID] = {}
        by_alias: dict[str, set[uuid.UUID]] = {}
        for ingredient_id, name, aliases in rows:
            if name in wanted:
                by_name[name] = ingredient_id
            for alias in aliases:
                if alias in wanted:
                    by_alias.setdefault(alias, set()).add(ingredient_id)
        found = {k: next(iter(ids)) for k, ids in by_alias.items() if len(ids) == 1}
        found.update(by_name)  # a canonical name beats an alias of another ingredient
        return found

    async def find_similar(self, name: str, limit: int = CANDIDATE_LIMIT) -> list[Candidate]:
        rows = await self._session.execute(_SIMILAR_SQL, {"q": name, "n": limit})
        return [Candidate(row.id, float(row.s)) for row in rows]


def get_ingredient_matcher(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> IngredientMatcher:
    return SqlIngredientMatcher(session)
