"""The `extract_recipe` job handler. Importing this module registers it with the worker."""

from functools import partial

from mise.config import Settings, get_settings
from mise.db.engine import get_sessionmaker
from mise.db.imports import SqlImportRepo
from mise.db.ingredients import SqlIngredientMatcher
from mise.extraction.audio import transcribe_url
from mise.extraction.service import AudioTranscriber, ExtractionDeps, run_import
from mise.extraction.transcript import fetch_transcript
from mise.extraction.whisper import get_transcriber
from mise.extraction.ytdlp import fetch_metadata
from mise.jobs.handlers import register
from mise.jobs.queue import Job, JobResult
from mise.pricing.deps import get_llm_client


def tier2_transcriber(settings: Settings) -> AudioTranscriber | None:
    """The audio transcriber, or None when TIER2_ENABLED is off. Loads no model by itself."""
    if not settings.TIER2_ENABLED:
        return None
    stt = get_transcriber(
        settings.WHISPER_MODEL,
        settings.WHISPER_COMPUTE_TYPE,
        settings.WHISPER_CPU_THREADS,
        settings.WHISPER_MODEL_DIR,
    )
    return partial(transcribe_url, stt=stt, timeout=settings.TIER2_TIMEOUT_SECONDS)


@register("extract_recipe")
async def extract_recipe(job: Job) -> JobResult:
    """Run URL extraction or structure user-provided text on the same job."""
    async with get_sessionmaker()() as session:
        deps = ExtractionDeps(
            repo=SqlImportRepo(session),
            matcher=SqlIngredientMatcher(session),
            llm=get_llm_client(),
            fetch_metadata=fetch_metadata,
            fetch_transcript=fetch_transcript,
            transcribe_audio=tier2_transcriber(get_settings()),
        )
        return await run_import(job, deps)
