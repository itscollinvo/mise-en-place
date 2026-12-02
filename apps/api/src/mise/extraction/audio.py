"""Tier 2 audio path (SSD 4.3): download audio, convert with ffmpeg, transcribe.

Everything happens inside one temp directory that is deleted on every exit path (success, error,
timeout, cancellation), so no media is ever persisted. yt-dlp and ffmpeg run as subprocesses that
are killed and reaped before the directory goes away. Neither the URL nor subprocess output is
put in an exception message or a log line. Tier 2 is best effort: every failure surfaces as
`AudioUnavailable`, which the caller turns into "keep the Tier 1 result".
"""

import asyncio
import sys
import tempfile
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Protocol

TIER2_MAX_DURATION_SECONDS = 900  # 15 minutes (SSD 4.3)
AUDIO_MAX_FILESIZE = "30M"
DOWNLOAD_TIMEOUT_SECONDS = 90.0
FFMPEG_TIMEOUT_SECONDS = 60.0
SOCKET_TIMEOUT_SECONDS = 10


class AudioUnavailable(Exception):
    """Tier 2 could not produce a transcript. `reason` is a short code, never page or URL text.

    Reasons: too_long, unavailable, download_failed, no_audio, ffmpeg_failed, transcribe_failed,
    timeout, empty.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ProcessFailed(Exception):
    """A subprocess exited non-zero. The caller maps it to a reason; output is not kept."""


class SpeechToText(Protocol):
    async def transcribe(self, wav: Path) -> str: ...


ProcessRunner = Callable[[Sequence[str], float], Awaitable[None]]


def tier2_eligible(duration_seconds: int | None) -> bool:
    """Tier 2 runs only for a known duration of at most 15 minutes."""
    return duration_seconds is not None and 0 < duration_seconds <= TIER2_MAX_DURATION_SECONDS


def download_args(url: str, out_dir: Path) -> list[str]:
    return [
        sys.executable,
        "-m",
        "yt_dlp",
        "-f",
        "bestaudio/best",
        "--max-filesize",
        AUDIO_MAX_FILESIZE,
        "--match-filters",
        f"duration<={TIER2_MAX_DURATION_SECONDS}",
        "--no-playlist",
        "--ignore-config",
        "--no-cookies",
        "--no-cookies-from-browser",
        "--socket-timeout",
        str(SOCKET_TIMEOUT_SECONDS),
        "--retries",
        "0",
        "--no-part",
        "--quiet",
        "--no-warnings",
        "--no-progress",
        "-o",
        str(out_dir / "source.%(ext)s"),
        "--",
        url,
    ]


def ffmpeg_args(src: Path, dst: Path) -> list[str]:
    return [
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(src),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-t",
        str(TIER2_MAX_DURATION_SECONDS),
        "-f",
        "wav",
        str(dst),
    ]


async def run_process(args: Sequence[str], timeout: float) -> None:
    """Run a subprocess to completion. Kills and reaps it on timeout, error or cancellation.

    Output is discarded. Raises AudioUnavailable("unavailable") if the binary is missing,
    AudioUnavailable("timeout") on timeout and ProcessFailed on a non-zero exit.
    """
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:  # FileNotFoundError, PermissionError
        raise AudioUnavailable("unavailable") from None
    try:
        async with asyncio.timeout(timeout):
            returncode = await proc.wait()
    except BaseException as exc:
        if proc.returncode is None:
            proc.kill()
        # Reap even while being cancelled, so no child outlives the temp dir.
        await asyncio.shield(proc.wait())
        if isinstance(exc, TimeoutError):
            raise AudioUnavailable("timeout") from None
        raise
    if returncode != 0:
        raise ProcessFailed


async def transcribe_url(
    url: str,
    *,
    stt: SpeechToText,
    timeout: float,
    run: ProcessRunner = run_process,
    tmp_root: Path | None = None,
) -> str:
    """Audio of `url` as text, or AudioUnavailable. The temp dir never outlives the call."""
    try:
        async with asyncio.timeout(timeout):
            with tempfile.TemporaryDirectory(prefix="mise-audio-", dir=tmp_root) as tmp:
                work = Path(tmp)
                try:
                    await run(download_args(url, work), DOWNLOAD_TIMEOUT_SECONDS)
                except ProcessFailed:
                    raise AudioUnavailable("download_failed") from None
                sources = sorted(work.glob("source.*"))
                if len(sources) != 1:
                    raise AudioUnavailable("no_audio")
                wav = work / "audio.wav"
                try:
                    await run(ffmpeg_args(sources[0], wav), FFMPEG_TIMEOUT_SECONDS)
                except ProcessFailed:
                    raise AudioUnavailable("ffmpeg_failed") from None
                if not wav.exists():
                    raise AudioUnavailable("ffmpeg_failed")
                try:
                    text = (await stt.transcribe(wav)).strip()
                except AudioUnavailable:
                    raise
                except Exception:
                    raise AudioUnavailable("transcribe_failed") from None
    except TimeoutError:
        raise AudioUnavailable("timeout") from None
    if not text:
        raise AudioUnavailable("empty")
    return text
