"""YouTube captions via youtube-transcript-api: manual English first, then auto-generated."""

import asyncio

from youtube_transcript_api import YouTubeTranscriptApi, YouTubeTranscriptApiException

from mise.log import get_logger

log = get_logger("mise.extraction")

TRANSCRIPT_TIMEOUT_SECONDS = 10.0
_LANGS = ["en"]


def _fetch_sync(video_id: str) -> str | None:
    listing = YouTubeTranscriptApi().list(video_id)
    try:
        transcript = listing.find_manually_created_transcript(_LANGS)
    except YouTubeTranscriptApiException:
        transcript = listing.find_generated_transcript(_LANGS)
    text = " ".join(s.text.strip() for s in transcript.fetch() if s.text.strip())
    return text or None


async def fetch_transcript(video_id: str) -> str | None:
    """English captions as one string, or None when there are none or the lookup fails.

    A missing transcript is normal (the caption alone may be enough), so every failure maps to
    None. Only the exception type is logged, never the text.
    """
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(_fetch_sync, video_id), TRANSCRIPT_TIMEOUT_SECONDS
        )
    except (YouTubeTranscriptApiException, TimeoutError, OSError) as exc:
        log.info("transcript_unavailable", error_type=type(exc).__name__)
        return None
