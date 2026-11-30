"""Import endpoints (SSD 7): start an extraction and read its job. Ownership comes from the
verified JWT; a job that is not the caller's is a 404 (never 403). URLs, captions and drafts are
never logged."""

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Response

from mise.auth import current_user
from mise.config import get_settings
from mise.db.imports import KIND, ImportRepo, get_import_repo, get_job_queue
from mise.errors import ApiError
from mise.extraction.service import cache_cutoff, copy_for_user, validate_import_url
from mise.extraction.urls import InvalidUrl, Resolver, system_resolver
from mise.jobs.queue import JobQueue
from mise.log import get_logger
from mise.schemas.imports import ImportAccepted, ImportRequest, JobOut, job_out

router = APIRouter(prefix="/v1", tags=["imports"])
log = get_logger("mise.imports")

UserId = Annotated[str, Depends(current_user)]
Repo = Annotated[ImportRepo, Depends(get_import_repo)]
Queue = Annotated[JobQueue, Depends(get_job_queue)]


def get_resolver() -> Resolver:
    """DNS resolver used for the SSRF check (overridden in tests)."""
    return system_resolver


ResolverDep = Annotated[Resolver, Depends(get_resolver)]


def _uid(user_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(user_id)
    except ValueError:
        raise ApiError(401, "unauthorized", "Invalid token subject") from None


@router.post(
    "/recipes/import",
    operation_id="importRecipe",
    status_code=202,
    responses={200: {"model": ImportAccepted, "description": "Cache hit: a copied draft"}},
)
async def import_recipe(
    body: ImportRequest,
    response: Response,
    user_id: UserId,
    repo: Repo,
    queue: Queue,
    resolver: ResolverDep,
) -> ImportAccepted:
    uid = _uid(user_id)
    try:
        target = await validate_import_url(body.url, resolver)
    except InvalidUrl as exc:
        raise ApiError(400, exc.code, str(exc)) from None

    now = datetime.now(UTC)
    # A cache hit costs no model call and does not count against the daily limit (SSD 4.2).
    cached = await repo.find_cached_result(target.url_hash, cache_cutoff(now))
    payload = {"url": target.url, "url_hash": target.url_hash}
    if cached is not None:
        job_id = await repo.create_succeeded_job(uid, payload, copy_for_user(cached))
        log.info("import_cache_hit", platform=target.platform)
        response.status_code = 200
        return ImportAccepted(job_id=job_id, status="succeeded", cached=True)

    limit = get_settings().IMPORTS_PER_DAY
    day = now.date()
    if not await repo.try_consume_import(uid, day, limit):
        raise ApiError(
            429, "rate_limited", f"Daily import limit of {limit} reached. Try again tomorrow."
        )
    try:
        job_id = await queue.enqueue(KIND, payload, user_id=uid)
    except Exception:
        await repo.refund_import(uid, day)
        raise
    log.info("import_enqueued", platform=target.platform)
    return ImportAccepted(job_id=job_id, status="queued")


@router.get("/jobs/{job_id}", operation_id="getJob")
async def get_job(job_id: uuid.UUID, user_id: UserId, repo: Repo) -> JobOut:
    row = await repo.get_job(_uid(user_id), job_id)
    if row is None:
        raise ApiError(404, "not_found", "Job not found")
    return job_out(row.id, row.status, row.result, row.error)
