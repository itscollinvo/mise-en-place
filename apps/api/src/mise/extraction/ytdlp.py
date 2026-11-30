"""Public metadata through the yt-dlp Python API (SSD 4.3 tier 1a).

Metadata only: `skip_download`, `no_playlist`, no cookies and no login. If the platform blocks
anonymous access the job fails permanently and the user is asked to paste the caption (tier 3).
Only title, caption, uploader, duration and chapters leave this module; the rest of yt-dlp's JSON
is dropped. Neither the URL nor any returned text is logged.
"""

import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import yt_dlp
from yt_dlp.utils import DownloadError, ExtractorError

from mise.extraction.errors import SourceError
from mise.jobs.errors import JobError, TransientJobError

METADATA_TIMEOUT_SECONDS = 20.0
SOCKET_TIMEOUT_SECONDS = 10
MAX_DURATION_SECONDS = 3600

Extract = Callable[[str], dict[str, Any] | None]


@dataclass(frozen=True)
class Chapter:
    title: str
    start_seconds: int


@dataclass(frozen=True)
class VideoMetadata:
    title: str
    description: str
    uploader: str | None
    duration_seconds: int | None
    chapters: list[Chapter] = field(default_factory=list)


def ydl_options() -> dict[str, Any]:
    return {
        "skip_download": True,
        "noplaylist": True,
        "playlist_items": "1",
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "ignoreconfig": True,  # never read a user or system yt-dlp config (cookies, proxies)
        "socket_timeout": SOCKET_TIMEOUT_SECONDS,
        "retries": 0,
        "extractor_retries": 0,
        "cookiefile": None,
        "cookiesfrombrowser": None,
        "username": None,
        "password": None,
    }


def _extract_sync(url: str) -> dict[str, Any] | None:
    with yt_dlp.YoutubeDL(ydl_options()) as ydl:
        info = ydl.extract_info(url, download=False)
        return ydl.sanitize_info(info) if info is not None else None


_LOGIN = re.compile(
    r"private|login|log in|sign in|cookies|authenticat|members[- ]only|age[- ]restrict|"
    r"confirm your age|not available|unavailable|removed|restricted|empty media response|"
    r"not granting access|no video formats|requires",
    re.IGNORECASE,
)
_TRANSIENT = re.compile(
    r"temporar|connection|name or service not known|network is unreachable|"
    r"remote end closed|ssl|eof occurred",
    re.IGNORECASE,
)
_STRICT_TRANSIENT = re.compile(
    r"\b429\b|too many requests|http error 5\d\d|timed out|timeout", re.IGNORECASE
)
_UNSUPPORTED = re.compile(
    r"unsupported url|no suitable extractor|is not a valid url", re.IGNORECASE
)

PASTE_HINT = "Paste the caption instead."


def classify_error(exc: BaseException) -> JobError:
    """Map a yt-dlp failure to a job error. Messages are fixed text (never yt-dlp's own, which
    can embed the URL or page content)."""
    text = str(exc)
    cause = getattr(exc, "exc_info", None)
    cause_exc = cause[1] if isinstance(cause, tuple) and len(cause) > 1 else None
    if _UNSUPPORTED.search(text):
        return SourceError("UNSUPPORTED_URL", "That link is not supported.")
    if _STRICT_TRANSIENT.search(text):
        return TransientJobError("video host rate-limited or unreachable")
    if _LOGIN.search(text):
        return SourceError(
            "PRIVATE_VIDEO", f"This video is private, removed or needs a login. {PASTE_HINT}"
        )
    if (
        _TRANSIENT.search(text)
        or isinstance(exc, TimeoutError | ConnectionError)
        or isinstance(cause_exc, TimeoutError | ConnectionError)
    ):
        return TransientJobError("video host rate-limited or unreachable")
    return SourceError("FETCH_FAILED", f"Could not read this video. {PASTE_HINT}")


def _chapters(raw: Any) -> list[Chapter]:
    out: list[Chapter] = []
    if isinstance(raw, list):
        for c in raw[:50]:
            if isinstance(c, dict) and isinstance(c.get("title"), str):
                start = c.get("start_time")
                out.append(Chapter(c["title"], int(start) if isinstance(start, int | float) else 0))
    return out


def parse_info(info: dict[str, Any] | None) -> VideoMetadata:
    if info is None:
        raise SourceError("FETCH_FAILED", f"Could not read this video. {PASTE_HINT}")
    if info.get("_type") == "playlist":
        entries = [e for e in info.get("entries") or [] if isinstance(e, dict)]
        if not entries:
            raise SourceError("UNSUPPORTED_URL", "That link is not a single video.")
        info = entries[0]
    duration = info.get("duration")
    seconds = int(duration) if isinstance(duration, int | float) else None
    if seconds is not None and seconds > MAX_DURATION_SECONDS:
        raise SourceError("TOO_LONG", f"That video is too long to import. {PASTE_HINT}")
    uploader = info.get("uploader") or info.get("channel")
    return VideoMetadata(
        title=str(info.get("title") or info.get("fulltitle") or "").strip(),
        description=str(info.get("description") or "").strip(),
        uploader=str(uploader) if uploader else None,
        duration_seconds=seconds,
        chapters=_chapters(info.get("chapters")),
    )


async def fetch_metadata(url: str, extract: Extract = _extract_sync) -> VideoMetadata:
    """Fetch public metadata for a normalized URL. Raises TransientJobError or SourceError."""
    try:
        info = await asyncio.wait_for(asyncio.to_thread(extract, url), METADATA_TIMEOUT_SECONDS)
    except TimeoutError:
        raise TransientJobError("metadata fetch timed out") from None
    except (DownloadError, ExtractorError, OSError) as exc:
        raise classify_error(exc) from None
    return parse_info(info)
