"""Tier 1 and 2 extraction flow (SSD 4.1 to 4.3): cache, metadata, captions, audio, structuring.

The flow depends only on the ports in `ExtractionDeps`, so tests run it with fakes. Nothing here
logs captions, transcripts or model output; logs carry counts and error types only.
"""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any

from mise.db.imports import ImportRepo
from mise.extraction import heuristic, jsonld, pagetext, web
from mise.extraction.audio import AudioUnavailable, tier2_eligible
from mise.extraction.errors import SourceError
from mise.extraction.structurer import structure_recipe
from mise.extraction.urls import (
    InvalidUrl,
    NormalizedUrl,
    Resolver,
    ensure_public_host,
    normalize_url,
    system_resolver,
    youtube_video_id,
)
from mise.extraction.ytdlp import VideoMetadata
from mise.jobs.errors import PermanentJobError, TransientJobError
from mise.jobs.queue import AwaitingInput, Job, JobResult
from mise.llm.client import MODEL_NAME, LLMClient, LLMResult
from mise.llm.errors import (
    LLMBudgetExceeded,
    LLMError,
    LLMSchemaError,
    LLMTimeout,
    LLMUnavailable,
)
from mise.log import get_logger
from mise.recipes.canonicalize import Canonicalizer, IngredientMatcher
from mise.schemas.imports import MODEL_CACHE, DraftIngredient, DraftStep, RecipeDraft

log = get_logger("mise.extraction")

CACHE_DAYS = 90
LOW_CONFIDENCE = 0.6  # SSD 4.3: below this the user should review or paste text
REVIEW_CONFIDENCE = 0.75
JSONLD_CONFIDENCE = 0.9  # a complete schema.org Recipe is the site's own data
MODEL_JSONLD = "jsonld"
PASTE_CODES = {
    "UNSUPPORTED_URL",
    "PRIVATE_VIDEO",
    "TOO_LONG",
    "NO_TEXT",
    "FETCH_FAILED",
    "STRUCTURING_FAILED",
    "LLM_BUDGET_EXCEEDED",
}

MetadataFetcher = Callable[[str], Awaitable[VideoMetadata]]
TranscriptFetcher = Callable[[str], Awaitable[str | None]]
PageFetcher = Callable[[str], Awaitable[str]]
AudioTranscriber = Callable[[str], Awaitable[str]]


@dataclass
class ExtractionDeps:
    repo: ImportRepo
    matcher: IngredientMatcher
    llm: LLMClient
    fetch_metadata: MetadataFetcher
    fetch_transcript: TranscriptFetcher
    resolver: Resolver = system_resolver
    now: Callable[[], datetime] = lambda: datetime.now(UTC)  # noqa: E731
    # Web pages; None means `web.fetch_page` with `resolver` for the SSRF checks of every hop.
    fetch_page: PageFetcher | None = None
    # Tier 2 audio transcription; None means Tier 2 is disabled (TIER2_ENABLED=false).
    transcribe_audio: AudioTranscriber | None = None


def cache_cutoff(now: datetime) -> datetime:
    return now - timedelta(days=CACHE_DAYS)


async def validate_import_url(raw: str, resolver: Resolver = system_resolver) -> NormalizedUrl:
    """Normalize and SSRF-check an import URL. Raises InvalidUrl."""
    normalized = normalize_url(raw)
    await ensure_public_host(normalized.host, resolver)
    return normalized


def copy_for_user(cached: dict[str, Any]) -> dict[str, Any]:
    """A cached result re-labelled as a free copy: no model, no cost."""
    return {
        **{key: value for key, value in cached.items() if key != "recipe_id"},
        "model_used": MODEL_CACHE,
        "cached": True,
    }


def compose_text(meta: VideoMetadata) -> str:
    """The tier-1 text for the heuristic: caption plus chapter titles."""
    parts = [meta.description]
    if meta.chapters:
        parts.append("Chapters:\n" + "\n".join(c.title for c in meta.chapters))
    return "\n\n".join(p for p in parts if p)


async def build_draft(data: dict[str, Any], matcher: IngredientMatcher) -> RecipeDraft:
    """Schema-validated model output to a draft, every ingredient line canonicalized."""
    items = data["ingredients"]
    names = [(i["name"] or i["raw_text"]) for i in items]
    matches = await Canonicalizer(matcher).canonicalize(names)
    ingredients = [
        DraftIngredient(
            raw_text=i["raw_text"],
            name=i["name"],
            qty=i["qty"],
            unit=i["unit"],
            prep_note=i["prep_note"],
            optional=i["optional"],
            ingredient_id=m.ingredient_id,
            match_status="matched" if m.ingredient_id else "unmatched",
        )
        for i, m in zip(items, matches, strict=True)
    ]
    return RecipeDraft(
        title=data["title"],
        servings=data["servings"],
        cook_minutes=data["cook_minutes"],
        cuisine=data["cuisine"],
        flavor_tags=data["flavor_tags"],
        texture_tags=data["texture_tags"],
        yields_leftovers=data["yields_leftovers"],
        leftover_servings=data["leftover_servings"],
        leftover_base_tag=data["leftover_base_tag"],
        consumes_leftover_tag=data["consumes_leftover_tag"],
        is_recipe_complete=data["is_recipe_complete"],
        missing=data["missing"],
        ingredients=ingredients,
        steps=[DraftStep(text=s["text"], timer_seconds=s["timer_seconds"]) for s in data["steps"]],
    )


async def call_structurer(
    llm: LLMClient,
    user_id: uuid.UUID,
    *,
    platform: str,
    title: str,
    caption: str,
    transcript: str | None = None,
    user_text: str | None = None,
) -> LLMResult:
    """The structuring call with model errors mapped to job errors (transient or permanent)."""
    try:
        return await structure_recipe(
            llm,
            user_id,
            platform=platform,
            title=title,
            caption=caption,
            transcript=transcript,
            user_text=user_text,
        )
    except (LLMUnavailable, LLMTimeout):
        raise TransientJobError("model server unavailable or timed out") from None
    except LLMBudgetExceeded:
        raise SourceError(
            "LLM_BUDGET_EXCEEDED", "Daily AI limit reached. Paste the recipe text instead."
        ) from None
    except LLMSchemaError:
        raise SourceError("STRUCTURING_FAILED", "Could not structure this recipe.") from None
    except LLMError:
        raise PermanentJobError("STRUCTURING_FAILED: Could not structure this recipe.") from None


async def run_web_extraction(
    user_id: uuid.UUID, target: NormalizedUrl, deps: ExtractionDeps
) -> dict[str, Any]:
    """Web path (SSD 4.2): schema.org Recipe JSON-LD first, the model on the page text otherwise.

    A JSON-LD recipe with a title, an ingredient and a step is used as is (no model call).
    There is no audio for a web page, so `needs_tier2` stays false; `needs_input` asks the user
    to review or paste text when the model is unsure or the recipe is incomplete.
    """
    fetch = deps.fetch_page or partial(web.fetch_page, resolver=deps.resolver)
    page = await fetch(target.url)

    fields = jsonld.recipe_from_html(page)
    if fields is not None and jsonld.is_complete(fields):
        data, confidence, model, needs_input = fields, JSONLD_CONFIDENCE, MODEL_JSONLD, False
        author = fields["author_handle"]
    else:
        title, text = pagetext.page_text(page)
        if not text:
            raise SourceError("NO_TEXT", "This page has no text to read. Paste the recipe text.")
        llm = await call_structurer(deps.llm, user_id, platform="web", title=title, caption=text)
        data = llm.data
        if not data["is_recipe"]:
            raise SourceError("NOT_A_RECIPE", "This page does not look like a recipe.")
        confidence = float(data["confidence"])
        model, needs_input = (
            MODEL_NAME,
            (confidence < LOW_CONFIDENCE or not data["is_recipe_complete"]),
        )
        author = fields["author_handle"] if fields is not None else None

    draft = await build_draft(data, deps.matcher)
    log.info(
        "extract_structured",
        platform="web",
        source=model,
        ingredient_count=len(draft.ingredients),
        unmatched_count=sum(1 for i in draft.ingredients if i.match_status == "unmatched"),
        confidence=round(confidence, 2),
    )
    return {
        "tier": 1,
        "platform": "web",
        "source_url": target.url,
        "author_handle": author,
        "draft": draft.model_dump(mode="json"),
        "extraction_confidence": confidence,
        "model_used": model,
        "needs_tier2": False,
        "needs_input": needs_input,
        "cached": False,
    }


async def run_import(job: Job, deps: ExtractionDeps) -> JobResult:
    """Route an import attempt and park recoverable jobs until the user supplies input."""
    pasted = job.payload.get("user_text")
    url = job.payload.get("url")
    provenance: dict[str, Any] = {"tier": 3 if pasted is not None else 1}
    if isinstance(url, str):
        try:
            target = normalize_url(url)
        except InvalidUrl:
            pass
        else:
            provenance.update(source_url=target.url, platform=target.platform)
    if job.payload.get("author_handle"):
        provenance["author_handle"] = job.payload["author_handle"]

    try:
        if pasted is None:
            result = await run_extraction(job, deps)
        else:
            if job.user_id is None or not isinstance(pasted, str) or not pasted.strip():
                raise SourceError("INVALID_JOB", "The import job is malformed.")
            llm = await call_structurer(
                deps.llm,
                job.user_id,
                platform=provenance.get("platform", "manual"),
                title="",
                caption="",
                user_text=pasted,
            )
            if not llm.data["is_recipe"]:
                raise SourceError("NOT_A_RECIPE", "This text does not look like a recipe.")
            draft = await build_draft(llm.data, deps.matcher)
            confidence = float(llm.data["confidence"])
            result = {
                **provenance,
                "draft": draft.model_dump(mode="json"),
                "extraction_confidence": confidence,
                "model_used": MODEL_NAME,
                "needs_tier2": False,
                "needs_input": not draft.is_recipe_complete or confidence < REVIEW_CONFIDENCE,
                "cached": False,
            }
    except SourceError as exc:
        if exc.code not in PASTE_CODES and not (pasted is not None and exc.code == "NOT_A_RECIPE"):
            raise
        return AwaitingInput({**provenance, "needs_tier2": False, "needs_input": True}, str(exc))

    if not result.get("cached") and (
        result.get("needs_input")
        or result.get("needs_tier2")
        or result["extraction_confidence"] < REVIEW_CONFIDENCE
    ):
        return AwaitingInput(
            {**result, "needs_input": True},
            "MORE_TEXT_NEEDED: Paste recipe text or edit the draft to finish the import.",
        )
    return result


async def run_extraction(job: Job, deps: ExtractionDeps) -> dict[str, Any]:
    """Run tier 1 for one job and return the result to store on the job row."""
    raw_url = job.payload.get("url")
    if job.user_id is None or not isinstance(raw_url, str):
        raise SourceError("INVALID_JOB", "The import job is malformed.")
    try:
        # Re-checked here (not only at the endpoint): DNS can change between enqueue and run.
        target = await validate_import_url(raw_url, deps.resolver)
    except InvalidUrl as exc:
        code = "UNSUPPORTED_URL"
        raise SourceError(code, str(exc)) from None

    cached = await deps.repo.find_cached_result(target.url_hash, cache_cutoff(deps.now()))
    if cached is not None:
        log.info("extract_cache_hit", platform=target.platform)
        return copy_for_user(cached)

    if target.platform == "web":
        return await run_web_extraction(job.user_id, target, deps)

    meta = await deps.fetch_metadata(target.url)
    video_id = youtube_video_id(target.url) if target.platform == "youtube" else None
    transcript = await deps.fetch_transcript(video_id) if video_id else None

    caption = compose_text(meta)
    if not (meta.title or caption or transcript):
        raise SourceError("NO_TEXT", "This video has no caption to read. Paste the recipe text.")
    sufficient = heuristic.text_is_sufficient("\n".join(t for t in (caption, transcript) if t))

    # Tier 2 only when enabled, the video has no caption track already, and it is short enough.
    tier2_wanted = deps.transcribe_audio is not None and transcript is None
    can_tier2 = tier2_wanted and tier2_eligible(meta.duration_seconds)
    audio_text: str | None = None
    tried_tier2 = False
    if can_tier2 and not sufficient:
        # Thin text: skip the Tier 1 model call and structure once with the audio.
        tried_tier2 = True
        audio_text = await try_tier2(deps, target.url, target.platform)

    structured = await structure_video(
        deps,
        job.user_id,
        platform=target.platform,
        title=meta.title,
        caption=caption,
        transcript=audio_text or transcript,
    )
    if structured is None:
        raise SourceError("NOT_A_RECIPE", "This video does not look like a recipe.")
    draft, confidence = structured

    if can_tier2 and not tried_tier2 and not draft.is_recipe_complete:
        # Enough text but an incomplete recipe: escalate with the audio (SSD 4.3).
        audio_text = await try_tier2(deps, target.url, target.platform)
        if audio_text:
            try:
                second = await structure_video(
                    deps,
                    job.user_id,
                    platform=target.platform,
                    title=meta.title,
                    caption=caption,
                    transcript=audio_text,
                )
            except (TransientJobError, SourceError) as exc:
                # The Tier 1 draft is already good enough to keep; do not retry the whole job.
                code = exc.code if isinstance(exc, SourceError) else "transient"
                log.info("tier2_structure_failed", platform=target.platform, code=code)
                second = None
            if second is None:
                audio_text = None  # keep the Tier 1 draft
            else:
                draft, confidence = second
    if tier2_wanted and not can_tier2 and (not sufficient or not draft.is_recipe_complete):
        log.info("tier2_skipped", platform=target.platform, reason="too_long")

    tier = 2 if audio_text else 1
    log.info(
        "extract_structured",
        platform=target.platform,
        tier=tier,
        ingredient_count=len(draft.ingredients),
        unmatched_count=sum(1 for i in draft.ingredients if i.match_status == "unmatched"),
        confidence=round(confidence, 2),
        text_sufficient=sufficient,
        has_transcript=transcript is not None,
    )
    if audio_text:
        needs_tier2 = False
        needs_input = confidence < LOW_CONFIDENCE or not draft.is_recipe_complete
    else:
        needs_tier2 = (not sufficient) or (not draft.is_recipe_complete)
        needs_input = confidence < LOW_CONFIDENCE
    return {
        "tier": tier,
        "platform": target.platform,
        "source_url": target.url,
        "author_handle": meta.uploader,
        "draft": draft.model_dump(mode="json"),
        "extraction_confidence": confidence,
        "model_used": MODEL_NAME,
        "needs_tier2": needs_tier2,
        "needs_input": needs_input,
        "cached": False,
    }


async def try_tier2(deps: ExtractionDeps, url: str, platform: str) -> str | None:
    """Transcribe the audio, or None when Tier 2 cannot help. Never fails the job.

    Only AudioUnavailable is caught: cancellation and unexpected errors still propagate. The log
    line carries the reason code, never the URL or any transcript.
    """
    if deps.transcribe_audio is None:
        return None
    try:
        return await deps.transcribe_audio(url)
    except AudioUnavailable as exc:
        log.info("tier2_skipped", platform=platform, reason=exc.reason)
        return None


async def structure_video(
    deps: ExtractionDeps,
    user_id: uuid.UUID,
    *,
    platform: str,
    title: str,
    caption: str,
    transcript: str | None,
) -> tuple[RecipeDraft, float] | None:
    """One structuring call for a video. None when the model says it is not a recipe."""
    llm = await call_structurer(
        deps.llm,
        user_id,
        platform=platform,
        title=title,
        caption=caption,
        transcript=transcript,
    )
    if not llm.data["is_recipe"]:
        return None
    return await build_draft(llm.data, deps.matcher), float(llm.data["confidence"])
