"""faster-whisper speech to text (SSD 4.3 tier 2).

The model is imported and loaded lazily on first use, so the API and tests never need the optional
`whisper` extra. One dedicated thread runs the model (concurrency 1). A transcript is never logged,
only the audio length and segment count.
"""

import asyncio
import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from typing import Any

from mise.extraction.audio import AudioUnavailable
from mise.log import get_logger

log = get_logger("mise.whisper")

ModelFactory = Callable[[], Any]


class WhisperTranscriber:
    def __init__(
        self,
        model_size: str = "small",
        compute_type: str = "int8",
        cpu_threads: int = 2,
        download_root: str | None = None,
        model_factory: ModelFactory | None = None,
    ) -> None:
        self.model_size = model_size
        self.compute_type = compute_type
        self.cpu_threads = cpu_threads
        self.download_root = download_root
        self._factory = model_factory
        self._model: Any = None
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="whisper")
        self.work: Future[str] | None = None  # the most recent executor job

    def _load_model(self) -> Any:
        with self._lock:
            if self._model is None:
                if self._factory is not None:
                    self._model = self._factory()
                else:
                    try:
                        from faster_whisper import WhisperModel
                    except ImportError:
                        raise AudioUnavailable("unavailable") from None
                    self._model = WhisperModel(
                        self.model_size,
                        device="cpu",
                        compute_type=self.compute_type,
                        cpu_threads=self.cpu_threads,
                        download_root=self.download_root,
                    )
            return self._model

    def _transcribe_sync(self, wav: Path, cancel: threading.Event) -> str:
        model = self._load_model()
        segments, info = model.transcribe(str(wav), beam_size=1, vad_filter=True, language=None)
        parts: list[str] = []
        for seg in segments:
            if cancel.is_set():
                break
            text = seg.text.strip()
            if text:
                parts.append(text)
        log.info(
            "whisper_transcribed",
            audio_seconds=round(float(getattr(info, "duration", 0.0)), 1),
            segment_count=len(parts),
        )
        return " ".join(parts)

    async def transcribe(self, wav: Path) -> str:
        cancel = threading.Event()
        # Kept so the caller can tell when the thread has really finished, even after this
        # coroutine was cancelled (the thread only notices `cancel` between segments).
        self.work = self._executor.submit(self._transcribe_sync, wav, cancel)
        try:
            return await asyncio.wrap_future(self.work)
        finally:
            cancel.set()


@lru_cache(maxsize=1)
def get_transcriber(
    model_size: str, compute_type: str, cpu_threads: int, download_root: str | None
) -> WhisperTranscriber:
    return WhisperTranscriber(model_size, compute_type, cpu_threads, download_root)
