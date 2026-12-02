"""Tier 2 audio path: no ffmpeg, network or Whisper model; subprocesses and the model are faked."""

import asyncio
import sys
import threading
import time
from collections.abc import Sequence
from concurrent.futures import Future
from pathlib import Path
from typing import Any

import pytest

from mise.extraction import audio
from mise.extraction.audio import (
    AudioUnavailable,
    ProcessFailed,
    download_args,
    ffmpeg_args,
    run_process,
    tier2_eligible,
    transcribe_url,
)
from mise.extraction.whisper import WhisperTranscriber

URL = "https://www.tiktok.com/@chef/video/123?secret=TOKEN"


@pytest.mark.parametrize(
    ("duration", "ok"),
    [(None, False), (0, False), (-5, False), (1, True), (900, True), (901, False)],
)
def test_eligibility_boundaries(duration: int | None, ok: bool) -> None:
    assert tier2_eligible(duration) is ok


def test_download_args_pin_the_safety_flags() -> None:
    args = download_args(URL, Path("out"))
    for flag in ("--no-playlist", "--ignore-config", "--no-cookies", "--no-cookies-from-browser"):
        assert flag in args
    assert args[args.index("--max-filesize") + 1] == "30M"
    assert args[args.index("--match-filters") + 1] == "duration<=900"
    assert args[args.index("-f") + 1] == "bestaudio/best"
    assert args[-2:] == ["--", URL]  # the URL can never be read as an option
    assert args[:3] == [sys.executable, "-m", "yt_dlp"]
    assert str(Path("out") / "source.%(ext)s") in args


def test_ffmpeg_args_make_mono_16k_wav_capped_at_fifteen_minutes() -> None:
    args = ffmpeg_args(Path("in.m4a"), Path("out.wav"))
    assert args[0] == "ffmpeg" and "-nostdin" in args and "-vn" in args
    assert args[args.index("-ac") + 1] == "1" and args[args.index("-ar") + 1] == "16000"
    assert args[args.index("-t") + 1] == "900"
    assert args[-1] == "out.wav"


class FakeSTT:
    def __init__(self, text: str = " hello world ", error: Exception | None = None) -> None:
        self.text, self.error = text, error
        self.seen: list[Path] = []

    async def transcribe(self, wav: Path) -> str:
        assert wav.exists()
        self.seen.append(wav)
        if self.error:
            raise self.error
        return self.text


class Runner:
    """Fakes yt-dlp (writes source.m4a) and ffmpeg (writes audio.wav) into the temp dir."""

    def __init__(
        self,
        fail: str | None = None,
        write_source: bool = True,
        hang: str | None = None,
        cancel_at: str | None = None,
    ) -> None:
        self.fail, self.write_source, self.hang, self.cancel_at = (
            fail,
            write_source,
            hang,
            cancel_at,
        )
        self.dirs: list[Path] = []
        self.calls: list[str] = []

    async def __call__(self, args: Sequence[str], timeout: float) -> None:
        step = "download" if "yt_dlp" in args else "ffmpeg"
        self.calls.append(step)
        if step == "download":
            out = Path(args[args.index("-o") + 1]).parent
            self.dirs.append(out)
            if self.write_source:
                (out / "source.m4a").write_bytes(b"audio")
        else:
            Path(args[-1]).write_bytes(b"RIFF")
        if self.hang == step:
            await asyncio.sleep(30)
        if self.cancel_at == step:
            raise asyncio.CancelledError
        if self.fail == step:
            raise ProcessFailed


def run_transcribe(runner: Runner, stt: Any, tmp_path: Path, timeout: float = 5.0) -> str:
    return asyncio.run(transcribe_url(URL, stt=stt, timeout=timeout, run=runner, tmp_root=tmp_path))


def test_success_returns_stripped_text_and_leaves_nothing_behind(tmp_path: Path) -> None:
    runner, stt = Runner(), FakeSTT()
    assert run_transcribe(runner, stt, tmp_path) == "hello world"
    assert runner.calls == ["download", "ffmpeg"] and len(stt.seen) == 1
    assert list(tmp_path.iterdir()) == [] and not runner.dirs[0].exists()


@pytest.mark.parametrize(
    ("runner", "stt", "reason"),
    [
        (Runner(fail="download"), FakeSTT(), "download_failed"),
        (Runner(write_source=False), FakeSTT(), "no_audio"),
        (Runner(fail="ffmpeg"), FakeSTT(), "ffmpeg_failed"),
        (Runner(), FakeSTT(error=RuntimeError("model blew up")), "transcribe_failed"),
        (Runner(), FakeSTT(text="   "), "empty"),
        (Runner(), FakeSTT(error=AudioUnavailable("unavailable")), "unavailable"),
    ],
)
def test_failures_map_to_reasons_and_clean_up(
    tmp_path: Path, runner: Runner, stt: FakeSTT, reason: str
) -> None:
    with pytest.raises(AudioUnavailable) as info:
        run_transcribe(runner, stt, tmp_path)
    assert info.value.reason == reason
    assert "TOKEN" not in str(info.value) and "tiktok" not in str(info.value)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("hang", ["download", "ffmpeg"])
def test_overall_timeout_cleans_up(tmp_path: Path, hang: str) -> None:
    runner = Runner(hang=hang)
    with pytest.raises(AudioUnavailable) as info:
        run_transcribe(runner, FakeSTT(), tmp_path, timeout=0.2)
    assert info.value.reason == "timeout"
    assert list(tmp_path.iterdir()) == []


def test_slow_transcription_times_out_and_cleans_up(tmp_path: Path) -> None:
    class Slow:
        async def transcribe(self, wav: Path) -> str:
            await asyncio.sleep(30)
            return "never"

    with pytest.raises(AudioUnavailable) as info:
        run_transcribe(Runner(), Slow(), tmp_path, timeout=0.2)
    assert info.value.reason == "timeout" and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("step", ["download", "ffmpeg"])
def test_cancellation_propagates_and_cleans_up(tmp_path: Path, step: str) -> None:
    runner = Runner(cancel_at=step)
    with pytest.raises(asyncio.CancelledError):
        run_transcribe(runner, FakeSTT(), tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_cancelling_the_task_during_transcription_cleans_up(tmp_path: Path) -> None:
    class Waiting:
        started = asyncio.Event()

        async def transcribe(self, wav: Path) -> str:
            self.started.set()
            await asyncio.sleep(30)
            return "never"

    async def scenario() -> None:
        stt = Waiting()
        task = asyncio.create_task(
            transcribe_url(URL, stt=stt, timeout=30, run=Runner(), tmp_root=tmp_path)
        )
        await stt.started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert list(tmp_path.iterdir()) == []


def test_run_process_kills_a_child_that_outlives_its_timeout() -> None:
    async def scenario() -> None:
        with pytest.raises(AudioUnavailable) as info:
            await run_process([sys.executable, "-c", "import time; time.sleep(10)"], 0.3)
        assert info.value.reason == "timeout"

    start = time.monotonic()
    asyncio.run(scenario())
    assert time.monotonic() - start < 8  # returned long before the child would exit


def test_run_process_reports_nonzero_exit_and_success() -> None:
    asyncio.run(run_process([sys.executable, "-c", "pass"], 10))
    with pytest.raises(ProcessFailed):
        asyncio.run(run_process([sys.executable, "-c", "raise SystemExit(3)"], 10))


def test_missing_binary_is_unavailable() -> None:
    with pytest.raises(AudioUnavailable) as info:
        asyncio.run(run_process(["definitely-not-a-real-binary-xyz"], 5))
    assert info.value.reason == "unavailable"


def test_busy_slot_skips_with_busy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(audio, "TIER2_SLOT_WAIT_SECONDS", 0.1)

    async def scenario() -> None:
        await audio._get_slot().acquire()  # another Tier 2 job is running
        runner = Runner()
        with pytest.raises(AudioUnavailable) as info:
            await transcribe_url(URL, stt=FakeSTT(), timeout=5, run=runner, tmp_root=tmp_path)
        assert info.value.reason == "busy" and runner.calls == []

    asyncio.run(scenario())
    assert list(tmp_path.iterdir()) == []


def test_slot_is_held_until_the_abandoned_thread_finishes(tmp_path: Path) -> None:
    class ThreadedSTT:
        """Like Whisper: a timed-out await leaves `work` running in a thread."""

        def __init__(self) -> None:
            self.work: Future[str] = Future()
            self.work.set_running_or_notify_cancel()  # a running thread cannot be cancelled

        async def transcribe(self, wav: Path) -> str:
            return await asyncio.wrap_future(self.work)  # never finishes by itself

    async def scenario() -> None:
        stt = ThreadedSTT()
        with pytest.raises(AudioUnavailable) as info:
            await transcribe_url(URL, stt=stt, timeout=0.2, run=Runner(), tmp_root=tmp_path)
        assert info.value.reason == "timeout"
        slot = audio._get_slot()
        assert slot.locked()  # the thread still runs, so no new job may start
        stt.work.set_result("late")  # the thread finishes (from another thread in real life)
        await asyncio.sleep(0.05)
        assert not slot.locked()

    asyncio.run(scenario())
    assert list(tmp_path.iterdir()) == []


def test_slot_is_released_after_every_outcome(tmp_path: Path) -> None:
    async def scenario() -> None:
        with pytest.raises(AudioUnavailable):
            await transcribe_url(
                URL, stt=FakeSTT(), timeout=5, run=Runner(fail="download"), tmp_root=tmp_path
            )
        assert not audio._get_slot().locked()
        text = await transcribe_url(URL, stt=FakeSTT(), timeout=5, run=Runner(), tmp_root=tmp_path)
        assert text == "hello world" and not audio._get_slot().locked()

    asyncio.run(scenario())


def test_oserror_creating_the_temp_dir_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*args: Any, **kwargs: Any) -> str:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(audio.tempfile, "mkdtemp", full)
    with pytest.raises(AudioUnavailable) as info:
        run_transcribe(Runner(), FakeSTT(), tmp_path)
    assert info.value.reason == "unavailable"


def test_oserror_while_working_is_unavailable_and_cleans_up(tmp_path: Path) -> None:
    class Disk(Runner):
        async def __call__(self, args: Sequence[str], timeout: float) -> None:
            await super().__call__(args, timeout)
            if "ffmpeg" in self.calls:
                raise OSError(28, "No space left on device")

    with pytest.raises(AudioUnavailable) as info:
        run_transcribe(Disk(), FakeSTT(), tmp_path)
    assert info.value.reason == "unavailable" and list(tmp_path.iterdir()) == []


def test_cleanup_failure_does_not_mask_the_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(path: Any) -> None:
        raise PermissionError("locked")

    monkeypatch.setattr(audio.shutil, "rmtree", broken)
    assert run_transcribe(Runner(), FakeSTT(), tmp_path) == "hello world"
    with pytest.raises(AudioUnavailable) as info:
        run_transcribe(Runner(fail="ffmpeg"), FakeSTT(), tmp_path)
    assert info.value.reason == "ffmpeg_failed"


def test_kill_takes_down_the_process_group_on_posix(monkeypatch: pytest.MonkeyPatch) -> None:
    killed: list[tuple[int, int]] = []

    class Proc:
        pid = 4242

        def kill(self) -> None:
            killed.append((self.pid, -1))

    monkeypatch.setattr(audio, "IS_POSIX", True)
    monkeypatch.setattr(audio.os, "killpg", lambda p, s: killed.append((p, int(s))), raising=False)
    audio._kill(Proc())  # type: ignore[arg-type]
    assert [pid for pid, _ in killed] == [4242] and killed[0][1] != -1
    monkeypatch.setattr(audio, "IS_POSIX", False)
    audio._kill(Proc())  # type: ignore[arg-type]
    assert killed[-1] == (4242, -1)


def test_module_constants_match_the_spec() -> None:
    assert audio.TIER2_MAX_DURATION_SECONDS == 900 and audio.AUDIO_MAX_FILESIZE == "30M"


class Seg:
    def __init__(self, text: str) -> None:
        self.text = text


class FakeModel:
    def __init__(self, texts: list[str], on_segment: Any = None) -> None:
        self.texts, self.on_segment, self.kwargs = texts, on_segment, {}

    def transcribe(self, path: str, **kwargs: Any) -> tuple[Any, Any]:
        self.kwargs = kwargs

        def gen() -> Any:
            for t in self.texts:
                if self.on_segment:
                    self.on_segment()
                yield Seg(t)

        return gen(), type("Info", (), {"duration": 12.0})()


def test_whisper_joins_segments_with_the_spec_settings() -> None:
    model = FakeModel([" one ", "", "two "])
    stt = WhisperTranscriber(model_factory=lambda: model)
    assert asyncio.run(stt.transcribe(Path("x.wav"))) == "one two"
    assert model.kwargs["beam_size"] == 1 and model.kwargs["vad_filter"] is True


def test_whisper_is_lazy_and_loads_the_model_once() -> None:
    loads: list[int] = []

    def factory() -> FakeModel:
        loads.append(1)
        return FakeModel(["a"])

    stt = WhisperTranscriber(model_factory=factory)
    assert loads == []
    asyncio.run(stt.transcribe(Path("x.wav")))
    asyncio.run(stt.transcribe(Path("x.wav")))
    assert loads == [1]


def test_whisper_stops_between_segments_when_cancelled() -> None:
    stt = WhisperTranscriber(model_factory=lambda: FakeModel([]))
    cancel = threading.Event()
    seen: list[str] = []

    def on_segment() -> None:
        seen.append("seg")
        cancel.set()

    stt._model = FakeModel(["a", "b", "c"], on_segment)
    out = stt._transcribe_sync(Path("x.wav"), cancel)
    assert seen == ["seg"] and out == ""  # the first segment was already pending when it stopped


def test_whisper_without_the_extra_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "faster_whisper", None)  # import raises ImportError
    with pytest.raises(AudioUnavailable) as info:
        asyncio.run(WhisperTranscriber().transcribe(Path("x.wav")))
    assert info.value.reason == "unavailable"
