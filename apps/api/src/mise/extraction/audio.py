"""Tier 2 audio path (SSD 4.3): download audio, convert with ffmpeg, transcribe.

Everything happens inside one temp directory that is deleted on every exit path (success, error,
timeout, cancellation), so no media is ever persisted. yt-dlp and ffmpeg run as subprocesses that
are killed and reaped before the directory goes away. Neither the URL nor subprocess output is
put in an exception message or a log line. Tier 2 is best effort: every failure surfaces as
`AudioUnavailable`, which the caller turns into "keep the Tier 1 result".
"""

import asyncio
import os
import shutil
import signal
import sys
import tempfile
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Protocol

from mise.log import get_logger

log = get_logger("mise.audio")

IS_POSIX = os.name == "posix"
TIER2_MAX_DURATION_SECONDS = 900  # 15 minutes (SSD 4.3)
AUDIO_MAX_FILESIZE = "30M"
DOWNLOAD_TIMEOUT_SECONDS = 90.0
FFMPEG_TIMEOUT_SECONDS = 60.0
SOCKET_TIMEOUT_SECONDS = 10
TIER2_SLOT_WAIT_SECONDS = 30.0  # longest a job waits for another Tier 2 job before skipping


class AudioUnavailable(Exception):
    """Tier 2 could not produce a transcript. `reason` is a short code, never page or URL text.

    Reasons: too_long, unavailable, download_failed, no_audio, ffmpeg_failed, transcribe_failed,
    timeout, empty, busy.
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


def _kill(proc: asyncio.subprocess.Process) -> None:
    """Kill the child, and on POSIX its whole process group (yt-dlp spawns ffmpeg)."""
    try:
        if IS_POSIX:
            os.killpg(  # type: ignore[attr-defined,unused-ignore]
                proc.pid, getattr(signal, "SIGKILL", signal.SIGTERM)
            )
        else:
            proc.kill()
    except ProcessLookupError:
        pass  # already gone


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
            start_new_session=IS_POSIX,  # own process group, so the whole tree can be killed
        )
    except OSError:  # FileNotFoundError, PermissionError
        raise AudioUnavailable("unavailable") from None
    try:
        async with asyncio.timeout(timeout):
            returncode = await proc.wait()
    except BaseException as exc:
        if proc.returncode is None:
            _kill(proc)
        # Reap even while being cancelled, so no child outlives the temp dir.
        await asyncio.shield(proc.wait())
        if isinstance(exc, TimeoutError):
            raise AudioUnavailable("timeout") from None
        raise
    if returncode != 0:
        raise ProcessFailed


# One Tier 2 job at a time: Whisper is CPU heavy, and a thread that outlives its timeout must not
# overlap the next job. Created lazily so it binds to the running loop (tests use several).
_slot: asyncio.Semaphore | None = None
_slot_loop: asyncio.AbstractEventLoop | None = None


def _get_slot() -> asyncio.Semaphore:
    global _slot, _slot_loop
    loop = asyncio.get_running_loop()
    if _slot is None or _slot_loop is not loop:
        _slot, _slot_loop = asyncio.Semaphore(1), loop
    return _slot


def _release_when_idle(slot: asyncio.Semaphore, stt: object) -> None:
    """Release the slot now, or once the transcriber's executor work has really finished."""
    work = getattr(stt, "work", None)
    if work is None or work.done():
        slot.release()
        return
    loop = asyncio.get_running_loop()
    work.add_done_callback(lambda _f: loop.call_soon_threadsafe(slot.release))


def _remove_tree(path: Path) -> None:
    try:
        shutil.rmtree(path)
    except OSError:
        # Never mask the real outcome. The message carries no path or user data.
        log.warning("tier2_cleanup_failed")


async def transcribe_url(
    url: str,
    *,
    stt: SpeechToText,
    timeout: float,
    run: ProcessRunner = run_process,
    tmp_root: Path | None = None,
) -> str:
    """Audio of `url` as text, or AudioUnavailable. The temp dir never outlives the call.

    Waits up to TIER2_SLOT_WAIT_SECONDS for the Tier 2 slot (not counted in `timeout`), then
    raises AudioUnavailable("busy"). The slot is held until any Whisper thread has finished.
    """
    slot = _get_slot()
    try:
        async with asyncio.timeout(TIER2_SLOT_WAIT_SECONDS):
            await slot.acquire()
    except TimeoutError:
        raise AudioUnavailable("busy") from None
    try:
        text = await _transcribe_in_tempdir(url, stt, timeout, run, tmp_root)
    finally:
        _release_when_idle(slot, stt)
    if not text:
        raise AudioUnavailable("empty")
    return text


async def _transcribe_in_tempdir(
    url: str, stt: SpeechToText, timeout: float, run: ProcessRunner, tmp_root: Path | None
) -> str:
    try:
        tmp = Path(tempfile.mkdtemp(prefix="mise-audio-", dir=tmp_root))
    except OSError:
        raise AudioUnavailable("unavailable") from None
    try:
        async with asyncio.timeout(timeout):
            try:
                await run(download_args(url, tmp), DOWNLOAD_TIMEOUT_SECONDS)
            except ProcessFailed:
                raise AudioUnavailable("download_failed") from None
            sources = sorted(tmp.glob("source.*"))
            if len(sources) != 1:
                raise AudioUnavailable("no_audio")
            wav = tmp / "audio.wav"
            try:
                await run(ffmpeg_args(sources[0], wav), FFMPEG_TIMEOUT_SECONDS)
            except ProcessFailed:
                raise AudioUnavailable("ffmpeg_failed") from None
            if not wav.exists():
                raise AudioUnavailable("ffmpeg_failed")
            try:
                return (await stt.transcribe(wav)).strip()
            except AudioUnavailable:
                raise
            except Exception:
                raise AudioUnavailable("transcribe_failed") from None
    except TimeoutError:
        raise AudioUnavailable("timeout") from None
    except OSError:
        raise AudioUnavailable("unavailable") from None
    finally:
        _remove_tree(tmp)
