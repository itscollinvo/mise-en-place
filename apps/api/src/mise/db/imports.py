"""Import persistence: quota, the URL-hash draft cache and owner-scoped job transitions.

Extraction jobs live in the generic `jobs` table (`kind = 'extract_recipe'`): the payload holds
`{"url", "url_hash"}` and the finished draft is `result`. Every read filters on the caller's
user_id (the API uses the service role, so RLS does not apply), except the draft cache, which is
deliberately shared across users (drafts hold recipe facts only, SSD 4.2).
"""

import json
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from hashlib import sha256
from typing import Annotated, Any, Protocol

from fastapi import Depends
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from mise.db.engine import get_sessionmaker
from mise.db.ingredients import SqlIngredientMatcher
from mise.db.recipes import RecipeSource, ResolvedIngredient, SqlRecipeRepo
from mise.db.session import get_session
from mise.errors import ApiError
from mise.extraction.urls import InvalidUrl, normalize_url
from mise.jobs.queue import JobQueue, PgJobQueue
from mise.recipes.canonicalize import Canonicalizer, normalize
from mise.schemas.recipes import RecipeCreate, RecipePatch

KIND = "extract_recipe"


@dataclass(frozen=True)
class JobRow:
    id: uuid.UUID
    status: str
    result: dict[str, Any] | None
    error: str | None
    text_submitted: bool = False


class ImportRepo(Protocol):
    async def find_cached_result(self, url_hash: str, since: datetime) -> dict[str, Any] | None:
        """The newest succeeded, non-copied draft result for this URL hash from any user."""
        ...

    async def try_consume_import(self, user_id: uuid.UUID, day: date, limit: int) -> bool:
        """Count one import for `day`; False (and no change) when `limit` is already reached."""
        ...

    async def refund_import(self, user_id: uuid.UUID, day: date) -> None: ...

    async def create_succeeded_job(
        self, user_id: uuid.UUID, payload: dict[str, Any], result: dict[str, Any]
    ) -> uuid.UUID: ...

    async def get_job(self, user_id: uuid.UUID, job_id: uuid.UUID) -> JobRow | None:
        """The caller's own extraction job, or None (also when it belongs to someone else)."""
        ...

    async def submit_text(self, user_id: uuid.UUID, job_id: uuid.UUID, pasted: str) -> JobRow: ...

    async def confirm(
        self, user_id: uuid.UUID, job_id: uuid.UUID, edits: RecipePatch | None
    ) -> uuid.UUID: ...

    async def cancel(self, user_id: uuid.UUID, job_id: uuid.UUID) -> None: ...


def text_payload(pasted: str) -> dict[str, str]:
    return {"user_text": pasted, "text_hash": sha256(pasted.encode("utf-8")).hexdigest()}


def _json(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


class SqlImportRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find_cached_result(self, url_hash: str, since: datetime) -> dict[str, Any] | None:
        row = (
            await self._session.execute(
                text(
                    """
                    select result - 'recipe_id' from jobs
                    where kind = cast(:kind as job_kind) and status = 'succeeded'
                      and payload->>'url_hash' = :h and run_after >= :since
                      and result->'draft' is not null
                      and coalesce(result->>'cached', 'false') <> 'true'
                    order by run_after desc limit 1
                    """
                ),
                {"kind": KIND, "h": url_hash, "since": since},
            )
        ).first()
        return None if row is None else dict(_json(row[0]))

    async def try_consume_import(self, user_id: uuid.UUID, day: date, limit: int) -> bool:
        row = (
            await self._session.execute(
                text(
                    """
                    insert into usage_counters (user_id, day, imports) values (:u, :d, 1)
                    on conflict (user_id, day) do update set imports = usage_counters.imports + 1
                    where usage_counters.imports < :limit
                    returning imports
                    """
                ),
                {"u": user_id, "d": day, "limit": limit},
            )
        ).first()
        await self._session.commit()
        return row is not None

    async def refund_import(self, user_id: uuid.UUID, day: date) -> None:
        await self._session.execute(
            text(
                "update usage_counters set imports = greatest(imports - 1, 0) "
                "where user_id = :u and day = :d"
            ),
            {"u": user_id, "d": day},
        )
        await self._session.commit()

    async def create_succeeded_job(
        self, user_id: uuid.UUID, payload: dict[str, Any], result: dict[str, Any]
    ) -> uuid.UUID:
        job_id: uuid.UUID = (
            await self._session.execute(
                text(
                    """
                    insert into jobs (kind, payload, user_id, status, done, result)
                    values (cast(:kind as job_kind), cast(:payload as jsonb), :u, 'succeeded',
                            true, cast(:result as jsonb))
                    returning id
                    """
                ),
                {
                    "kind": KIND,
                    "payload": json.dumps(payload),
                    "u": user_id,
                    "result": json.dumps(result),
                },
            )
        ).scalar_one()
        await self._session.commit()
        return job_id

    async def get_job(self, user_id: uuid.UUID, job_id: uuid.UUID) -> JobRow | None:
        found = await self._read_job(user_id, job_id)
        return found[0] if found else None

    async def submit_text(self, user_id: uuid.UUID, job_id: uuid.UUID, pasted: str) -> JobRow:
        row, payload = await self._lock_job(user_id, job_id)
        submitted = text_payload(pasted)
        if payload.get("text_hash") == submitted["text_hash"] and row.status != "cancelled":
            return row
        if row.status != "needs_input":
            raise ApiError(409, "job_not_waiting", "This job is not waiting for recipe text.")
        # Pasted text is private, even when it supplements a URL extraction.
        payload.pop("url_hash", None)
        payload.update(submitted)
        if row.result and row.result.get("author_handle"):
            payload["author_handle"] = row.result["author_handle"]
        await self._session.execute(
            text("""
                update jobs set status = 'queued', done = false, attempts = 0, error = null,
                    run_after = now(), payload = cast(:payload as jsonb)
                where id = :id and user_id = :u
            """),
            {"id": job_id, "u": user_id, "payload": json.dumps(payload)},
        )
        await self._session.commit()
        return JobRow(job_id, "queued", None, None, text_submitted=True)

    async def confirm(
        self, user_id: uuid.UUID, job_id: uuid.UUID, edits: RecipePatch | None
    ) -> uuid.UUID:
        row, payload = await self._lock_job(user_id, job_id)
        result = row.result or {}
        if recipe_id := result.get("recipe_id"):
            return uuid.UUID(recipe_id)
        if row.status != "succeeded" and not (row.status == "needs_input" and edits):
            raise ApiError(409, "job_not_ready", "This job does not have a draft ready to save.")

        draft = result.get("draft") or {}
        changes = edits.model_dump(exclude_unset=True) if edits else {}
        try:
            recipe = RecipeCreate.model_validate({**draft, **changes})
        except ValidationError:
            raise ApiError(
                422, "invalid_draft", "Complete the recipe fields before saving."
            ) from None

        names = {
            normalize(item["raw_text"]): item.get("name") or item["raw_text"]
            for item in draft.get("ingredients", [])
        }
        matches = await Canonicalizer(SqlIngredientMatcher(self._session)).canonicalize(
            [names.get(normalize(item.raw_text), item.raw_text) for item in recipe.ingredients]
        )
        ingredients = [
            ResolvedIngredient(item, match.ingredient_id)
            for item, match in zip(recipe.ingredients, matches, strict=True)
        ]
        source_url = result.get("source_url") or payload.get("url")
        source = RecipeSource(extraction_confidence=result.get("extraction_confidence"))
        if source_url:
            try:
                target = normalize_url(source_url)
            except InvalidUrl:
                pass  # A legacy job may have reached fallback with an invalid URL.
            else:
                source = RecipeSource(
                    source_type="url" if target.platform == "web" else "video",
                    source_url=target.url,
                    source_url_hash=target.url_hash,
                    platform=target.platform,
                    author_handle=result.get("author_handle"),
                    extraction_confidence=result.get("extraction_confidence"),
                )
        saved = await SqlRecipeRepo(self._session).create(
            user_id, recipe, ingredients, source=source
        )

        await self._session.execute(
            text("""
                update jobs set status = 'succeeded', error = null,
                    result = cast(:result as jsonb),
                    payload = case when status = 'needs_input' then payload - 'url_hash'
                        else payload end
                where id = :id and user_id = :u
            """),
            {
                "id": job_id,
                "u": user_id,
                "result": json.dumps(
                    {
                        **result,
                        "recipe_id": str(saved.id),
                        "needs_input": False,
                        "needs_tier2": False,
                    }
                ),
            },
        )
        await self._session.commit()
        return saved.id

    async def cancel(self, user_id: uuid.UUID, job_id: uuid.UUID) -> None:
        row, _ = await self._lock_job(user_id, job_id)
        if row.status == "cancelled":
            return
        if row.status != "needs_input":
            raise ApiError(409, "job_not_waiting", "This job is not waiting for recipe text.")
        await self._session.execute(
            text(
                "update jobs set status = 'cancelled', error = null where id = :id and user_id = :u"
            ),
            {"id": job_id, "u": user_id},
        )
        await self._session.commit()

    async def _lock_job(
        self, user_id: uuid.UUID, job_id: uuid.UUID
    ) -> tuple[JobRow, dict[str, Any]]:
        found = await self._read_job(user_id, job_id, lock=True)
        if found is None:
            raise ApiError(404, "not_found", "Job not found")
        return found

    async def _read_job(
        self, user_id: uuid.UUID, job_id: uuid.UUID, *, lock: bool = False
    ) -> tuple[JobRow, dict[str, Any]] | None:
        locking = "for update" if lock else ""
        row = (
            await self._session.execute(
                text(
                    f"""
                    select id, result, error, payload,
                        case when status = 'needs_input' and run_after <= now() - interval '7 days'
                             then 'cancelled' else status end as status
                    from jobs
                    where id = :id and user_id = :u and kind = cast(:kind as job_kind)
                    {locking}
                    """
                ),
                {"id": job_id, "u": user_id, "kind": KIND},
            )
        ).first()
        if row is None:
            return None
        result = _json(row.result)
        payload = dict(_json(row.payload))
        return (
            JobRow(row.id, row.status, result, row.error, text_submitted="text_hash" in payload),
            payload,
        )


def get_import_repo(session: Annotated[AsyncSession, Depends(get_session)]) -> ImportRepo:
    return SqlImportRepo(session)


def get_job_queue() -> JobQueue:
    return PgJobQueue(get_sessionmaker())
