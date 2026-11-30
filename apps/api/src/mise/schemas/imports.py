"""Import and job schemas (SSD 4, 7). The draft is a recipe awaiting user confirmation: it is not
a saved recipe, so it has no ids except the canonical ingredient match of each line."""

import re
import uuid
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from mise.extraction.errors import ERROR_CODES
from mise.extraction.structurer import MAX_TEXT_CHARS
from mise.schemas.recipes import RecipePatch

JobStatus = Literal[
    "queued", "running", "structuring", "needs_input", "succeeded", "failed", "cancelled"
]
ExtractionPlatform = Literal["tiktok", "instagram", "facebook", "youtube", "web"]
MatchStatus = Literal["matched", "unmatched"]
MODEL_CACHE = "cache"


class ImportRequest(BaseModel):
    url: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2048)]


class JobTextRequest(BaseModel):
    text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TEXT_CHARS)
    ]

    @field_validator("text")
    @classmethod
    def no_null_characters(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Recipe text cannot contain null characters")
        return value


class TextImportRequest(JobTextRequest):
    source_url: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2048)]
        | None
    ) = None


class ConfirmJobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    draft: RecipePatch | None = None


class ConfirmJobOut(BaseModel):
    recipe_id: uuid.UUID


class DraftIngredient(BaseModel):
    raw_text: str
    name: str
    qty: float | None
    unit: str | None
    prep_note: str | None
    optional: bool
    # The canonical catalog row this line matched; null when unmatched (raw_text is kept).
    ingredient_id: uuid.UUID | None
    match_status: MatchStatus


class DraftStep(BaseModel):
    text: str
    timer_seconds: int | None


class RecipeDraft(BaseModel):
    title: str
    servings: int | None
    cook_minutes: int | None
    cuisine: str | None
    flavor_tags: list[str]
    texture_tags: list[str]
    yields_leftovers: bool
    leftover_servings: int | None
    leftover_base_tag: str | None
    consumes_leftover_tag: str | None
    is_recipe_complete: bool
    missing: list[str]
    ingredients: list[DraftIngredient]
    steps: list[DraftStep]


class ImportAccepted(BaseModel):
    """202 for a queued job; 200 with status 'succeeded' when a cached draft was copied."""

    job_id: uuid.UUID
    status: JobStatus
    cached: bool = False


class JobOut(BaseModel):
    job_id: uuid.UUID
    status: JobStatus
    tier: int | None = Field(default=None, description="Extraction tier that produced the draft")
    platform: ExtractionPlatform | None = None
    source_url: str | None = None
    author_handle: str | None = None
    draft: RecipeDraft | None = None
    extraction_confidence: float | None = None
    model_used: str | None = None
    recipe_id: uuid.UUID | None = None
    # True when the text was thin or the recipe incomplete, so tier 2 (audio) should run.
    needs_tier2: bool = False
    # True when confidence is below 0.6: the user should review or paste text (tier 3).
    needs_input: bool = False
    cached: bool = False
    error_code: str | None = None
    error: str | None = None


_ERROR_RE = re.compile(r"^(?:\w+Error:\s*)?(?P<code>[A-Z][A-Z_]{3,}):\s*(?P<msg>.+)$", re.DOTALL)


def split_error(raw: str | None) -> tuple[str | None, str | None]:
    """Split a stored job error ("SourceError: PRIVATE_VIDEO: message") into (code, message).

    Only known codes are exposed; any other text (transient failures, timeouts, exception
    names) is replaced by a generic message so internals do not leak to clients.
    """
    if not raw:
        return None, None
    m = _ERROR_RE.match(raw.strip())
    if m and m.group("code") in ERROR_CODES:
        return m.group("code"), m.group("msg").strip()
    return "EXTRACTION_FAILED", "We could not read this link. Paste the recipe text instead."


def job_out(
    job_id: uuid.UUID,
    status: str,
    result: dict[str, Any] | None,
    error: str | None,
    *,
    text_submitted: bool = False,
) -> JobOut:
    """Build the API view of a job row, including partial drafts when input is needed."""
    public_status = "structuring" if text_submitted and status == "running" else status
    out = JobOut.model_validate(
        {"job_id": job_id, "status": public_status, "tier": 3 if text_submitted else None}
    )
    if status in ("succeeded", "needs_input") and result:
        out.tier = out.tier or result.get("tier")
        out.platform = result.get("platform")
        out.source_url = result.get("source_url")
        out.author_handle = result.get("author_handle")
        out.draft = RecipeDraft.model_validate(result["draft"]) if result.get("draft") else None
        out.extraction_confidence = result.get("extraction_confidence")
        out.model_used = result.get("model_used")
        out.recipe_id = uuid.UUID(result["recipe_id"]) if result.get("recipe_id") else None
        out.needs_tier2 = bool(result.get("needs_tier2"))
        out.needs_input = bool(result.get("needs_input"))
        out.cached = bool(result.get("cached"))
    if status in ("failed", "needs_input"):
        out.error_code, out.error = split_error(error)
    if status == "needs_input":
        out.needs_input = True
        if out.error is None:
            out.error_code = "MORE_TEXT_NEEDED"
            out.error = "Paste recipe text or edit the draft to finish the import."
    return out
