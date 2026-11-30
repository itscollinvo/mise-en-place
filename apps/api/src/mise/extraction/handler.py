"""The `extract_recipe` job handler. Importing this module registers it with the worker."""

from typing import Any

from mise.db.engine import get_sessionmaker
from mise.db.imports import SqlImportRepo
from mise.db.ingredients import SqlIngredientMatcher
from mise.extraction.service import ExtractionDeps, run_extraction
from mise.extraction.transcript import fetch_transcript
from mise.extraction.ytdlp import fetch_metadata
from mise.jobs.handlers import register
from mise.jobs.queue import Job
from mise.pricing.deps import get_llm_client


@register("extract_recipe")
async def extract_recipe(job: Job) -> dict[str, Any] | None:
    """Tier 1: cache, metadata, captions, structuring. The result is stored on the job row."""
    async with get_sessionmaker()() as session:
        deps = ExtractionDeps(
            repo=SqlImportRepo(session),
            matcher=SqlIngredientMatcher(session),
            llm=get_llm_client(),
            fetch_metadata=fetch_metadata,
            fetch_transcript=fetch_transcript,
        )
        return await run_extraction(job, deps)
