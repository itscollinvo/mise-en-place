"""yt-dlp metadata and transcript wrappers, with yt-dlp and youtube-transcript-api mocked."""

import asyncio
from typing import Any

import pytest
from yt_dlp.utils import DownloadError, ExtractorError

from mise.extraction import transcript as transcript_mod
from mise.extraction.errors import SourceError
from mise.extraction.ytdlp import (
    MAX_DURATION_SECONDS,
    classify_error,
    fetch_metadata,
    parse_info,
    ydl_options,
)
from mise.jobs.errors import PermanentJobError, TransientJobError

URL = "https://www.tiktok.com/@a/video/1"


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


def test_options_never_download_or_log_in() -> None:
    o = ydl_options()
    assert o["skip_download"] is True and o["noplaylist"] is True
    assert o["socket_timeout"] > 0 and o["ignoreconfig"] is True
    assert o["cookiefile"] is None and o["cookiesfrombrowser"] is None
    assert o["username"] is None and o["password"] is None


def test_metadata_keeps_only_the_allowed_fields() -> None:
    info = {
        "title": " Noodles ",
        "description": "2 cups flour",
        "uploader": "chef",
        "duration": 61.7,
        "chapters": [{"title": "Prep", "start_time": 0.0, "end_time": 5}],
        "thumbnail": "https://x/y.jpg",
        "formats": [{"url": "https://cdn/x.mp4"}],
        "uploader_id": "999",
    }
    meta = _run(fetch_metadata(URL, extract=lambda u: info))
    assert (meta.title, meta.description, meta.uploader, meta.duration_seconds) == (
        "Noodles",
        "2 cups flour",
        "chef",
        61,
    )
    assert [(c.title, c.start_seconds) for c in meta.chapters] == [("Prep", 0)]
    assert set(vars(meta)) == {"title", "description", "uploader", "duration_seconds", "chapters"}


def test_playlist_result_uses_first_entry_and_empty_playlist_is_unsupported() -> None:
    meta = parse_info({"_type": "playlist", "entries": [{"title": "t", "description": "d"}]})
    assert meta.title == "t"
    with pytest.raises(SourceError) as exc:
        parse_info({"_type": "playlist", "entries": []})
    assert exc.value.code == "UNSUPPORTED_URL"


def test_too_long_is_permanent() -> None:
    with pytest.raises(SourceError) as exc:
        parse_info({"title": "t", "duration": MAX_DURATION_SECONDS + 1})
    assert exc.value.code == "TOO_LONG"


def test_no_info_is_permanent() -> None:
    with pytest.raises(PermanentJobError):
        parse_info(None)


@pytest.mark.parametrize(
    "message",
    [
        "ERROR: [TikTok] 1: HTTP Error 429: Too Many Requests",
        "ERROR: [youtube] x: HTTP Error 503: Service Unavailable",
        "ERROR: Unable to download webpage: The read operation timed out",
        "ERROR: [Instagram] x: Connection reset by peer",
    ],
)
def test_transient_errors_are_retryable(message: str) -> None:
    def boom(u: str) -> None:
        raise DownloadError(message)

    with pytest.raises(TransientJobError):
        _run(fetch_metadata(URL, extract=boom))


@pytest.mark.parametrize(
    ("message", "code"),
    [
        (
            "ERROR: [youtube] x: Private video. Sign in if you've been granted access",
            "PRIVATE_VIDEO",
        ),
        (
            "ERROR: [Instagram] x: Instagram sent an empty media response. Check the post",
            "PRIVATE_VIDEO",
        ),
        (
            "ERROR: [Instagram] x: login required to access this content; use --cookies",
            "PRIVATE_VIDEO",
        ),
        ("ERROR: [facebook] x: Video unavailable", "PRIVATE_VIDEO"),
        ("ERROR: Unsupported URL: https://example.com/a", "UNSUPPORTED_URL"),
        ("ERROR: something odd happened", "FETCH_FAILED"),
    ],
)
def test_blocked_and_unsupported_are_permanent(message: str, code: str) -> None:
    def boom(u: str) -> None:
        raise ExtractorError(message)

    with pytest.raises(SourceError) as exc:
        _run(fetch_metadata(URL, extract=boom))
    assert exc.value.code == code
    # The user-facing text never echoes yt-dlp's own message (it can embed the URL or page text).
    assert "https://" not in str(exc.value)


def test_timeout_is_transient(monkeypatch: pytest.MonkeyPatch) -> None:
    import mise.extraction.ytdlp as mod

    monkeypatch.setattr(mod, "METADATA_TIMEOUT_SECONDS", 0.05)

    def slow(u: str) -> None:
        import time

        time.sleep(0.3)

    with pytest.raises(TransientJobError):
        _run(fetch_metadata(URL, extract=slow))


def test_classify_connection_error_by_type() -> None:
    assert isinstance(classify_error(ConnectionResetError("x")), TransientJobError)


# --- transcripts ---------------------------------------------------------------------------


class _Snippet:
    def __init__(self, text: str) -> None:
        self.text = text


class _Transcript:
    def __init__(self, texts: list[str]) -> None:
        self.texts = texts

    def fetch(self) -> list[_Snippet]:
        return [_Snippet(t) for t in self.texts]


class _Listing:
    def __init__(self, manual: list[str] | None, generated: list[str] | None) -> None:
        self.manual, self.generated = manual, generated
        self.asked: list[str] = []

    def find_manually_created_transcript(self, langs: list[str]) -> _Transcript:
        from youtube_transcript_api import NoTranscriptFound

        self.asked.append("manual")
        if self.manual is None:
            raise NoTranscriptFound("vid", langs, None)  # type: ignore[arg-type]
        return _Transcript(self.manual)

    def find_generated_transcript(self, langs: list[str]) -> _Transcript:
        from youtube_transcript_api import NoTranscriptFound

        self.asked.append("generated")
        if self.generated is None:
            raise NoTranscriptFound("vid", langs, None)  # type: ignore[arg-type]
        return _Transcript(self.generated)


def _patch_api(monkeypatch: pytest.MonkeyPatch, listing: _Listing | Exception) -> None:
    class FakeApi:
        def list(self, video_id: str) -> _Listing:
            if isinstance(listing, Exception):
                raise listing
            return listing

    monkeypatch.setattr(transcript_mod, "YouTubeTranscriptApi", FakeApi)


def test_manual_captions_win_over_auto(monkeypatch: pytest.MonkeyPatch) -> None:
    listing = _Listing(["one", " two "], ["auto"])
    _patch_api(monkeypatch, listing)
    assert _run(transcript_mod.fetch_transcript("vid")) == "one two"
    assert listing.asked == ["manual"]


def test_auto_captions_are_the_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    listing = _Listing(None, ["auto text"])
    _patch_api(monkeypatch, listing)
    assert _run(transcript_mod.fetch_transcript("vid")) == "auto text"
    assert listing.asked == ["manual", "generated"]


def test_no_captions_or_api_failure_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_api(monkeypatch, _Listing(None, None))
    assert _run(transcript_mod.fetch_transcript("vid")) is None
    _patch_api(monkeypatch, OSError("network down"))
    assert _run(transcript_mod.fetch_transcript("vid")) is None
