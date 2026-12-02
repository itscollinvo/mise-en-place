"""Tier 2 routing in the extraction flow: audio transcript, escalation, skips and fallbacks."""

import asyncio
import json
from typing import Any

import pytest
import structlog.testing

from extraction_samples import RESPONSES
from import_fakes import FakeFetchers, FakeTranscriber, metadata
from mise.config import Settings
from mise.extraction.audio import AudioUnavailable
from mise.extraction.handler import tier2_transcriber
from mise.extraction.service import run_import
from mise.extraction.whisper import get_transcriber
from mise.jobs.queue import AwaitingInput
from mise.llm.client import LLMResult
from mise.llm.errors import LLMBudgetExceeded, LLMSchemaError, LLMTimeout, LLMUnavailable
from test_extraction_service import URLS, StubLLM, deps, job, run

THIN = "Easy banana pancakes, link in comments!"
RICH = "Ingredients\n8 oz spaghetti\n4 tbsp butter\n4 cloves garlic\n1/2 cup parmesan"
SPOKEN = "SPOKENWORDS two ripe bananas and two eggs"
COMPLETE = RESPONSES["tiktok"]
INCOMPLETE = {**RESPONSES["tiktok"], "is_recipe_complete": False, "confidence": 0.7}


class ScriptedLLM(StubLLM):
    """Answers each call from `answers` in order and records the user message."""

    def __init__(self, *answers: dict[str, Any]) -> None:
        super().__init__()
        self.answers = list(answers)
        self.users: list[str] = []

    async def call(self, **kwargs: Any) -> LLMResult:
        self.users.append(kwargs["user"])
        self.calls += 1
        return LLMResult(self.answers.pop(0), 1, 1)


def fetchers(caption: str, duration: int | None = 120) -> FakeFetchers:
    return FakeFetchers(metadata("Pancakes", caption, duration))


def test_thin_caption_goes_straight_to_audio_with_one_model_call() -> None:
    llm, stt = ScriptedLLM(COMPLETE), FakeTranscriber(SPOKEN)
    result = run(job(), deps(fetchers=fetchers(THIN), llm=llm, transcriber=stt))
    assert stt.calls == [URLS["tiktok"]]
    assert llm.calls == 1
    assert "<transcript>" in llm.users[0] and SPOKEN in llm.users[0] and THIN in llm.users[0]
    assert result["tier"] == 2 and result["needs_tier2"] is False and result["needs_input"] is False


def test_incomplete_draft_escalates_with_a_second_call() -> None:
    llm, stt = ScriptedLLM(INCOMPLETE, COMPLETE), FakeTranscriber(SPOKEN)
    result = run(job(), deps(fetchers=fetchers(RICH), llm=llm, transcriber=stt))
    assert llm.calls == 2 and len(stt.calls) == 1
    assert "<transcript>" not in llm.users[0] and SPOKEN in llm.users[1]
    assert result["tier"] == 2 and result["needs_tier2"] is False
    assert result["draft"]["is_recipe_complete"] is True


def test_complete_tier1_draft_never_transcribes() -> None:
    llm, stt = ScriptedLLM(COMPLETE), FakeTranscriber()
    result = run(job(), deps(fetchers=fetchers(RICH), llm=llm, transcriber=stt))
    assert stt.calls == [] and result["tier"] == 1 and result["needs_tier2"] is False


@pytest.mark.parametrize("duration", [901, 3000, None])
def test_videos_over_fifteen_minutes_or_unknown_skip_tier2(duration: int | None) -> None:
    llm, stt = ScriptedLLM(INCOMPLETE), FakeTranscriber()
    with structlog.testing.capture_logs() as logs:
        result = run(job(), deps(fetchers=fetchers(THIN, duration), llm=llm, transcriber=stt))
    assert stt.calls == [] and llm.calls == 1
    assert result["tier"] == 1 and result["needs_tier2"] is True
    assert {"event": "tier2_skipped", "reason": "too_long"}.items() <= logs[0].items()


def test_fifteen_minutes_exactly_still_runs() -> None:
    stt = FakeTranscriber(SPOKEN)
    run(job(), deps(fetchers=fetchers(THIN, 900), llm=ScriptedLLM(COMPLETE), transcriber=stt))
    assert len(stt.calls) == 1


def test_no_transcriber_keeps_tier1_behaviour() -> None:
    llm = ScriptedLLM(INCOMPLETE)
    d = deps(fetchers=fetchers(THIN), llm=llm)
    assert d.transcribe_audio is None
    result = asyncio.run(run_import(job(), d))
    assert isinstance(result, AwaitingInput) and result.result["tier"] == 1
    assert result.result["needs_tier2"] is True and llm.calls == 1


@pytest.mark.parametrize("reason", ["download_failed", "timeout", "unavailable", "empty"])
def test_tier2_failure_falls_back_to_the_tier1_result(reason: str) -> None:
    llm, stt = ScriptedLLM(INCOMPLETE), FakeTranscriber(error=AudioUnavailable(reason))
    with structlog.testing.capture_logs() as logs:
        result = run(job(), deps(fetchers=fetchers(THIN), llm=llm, transcriber=stt))
    assert result["tier"] == 1 and result["needs_tier2"] is True
    assert llm.calls == 1 and "<transcript>" not in llm.users[0]
    assert any(x["event"] == "tier2_skipped" and x["reason"] == reason for x in logs)


def test_tier2_failure_on_escalation_keeps_the_first_draft() -> None:
    llm = ScriptedLLM(INCOMPLETE)
    stt = FakeTranscriber(error=AudioUnavailable("ffmpeg_failed"))
    result = run(job(), deps(fetchers=fetchers(RICH), llm=llm, transcriber=stt))
    assert llm.calls == 1 and result["tier"] == 1 and result["needs_tier2"] is True


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (LLMTimeout("slow"), "transient"),
        (LLMUnavailable("down"), "transient"),
        (LLMBudgetExceeded("cap"), "LLM_BUDGET_EXCEEDED"),
        (LLMSchemaError("bad"), "STRUCTURING_FAILED"),
    ],
)
def test_second_call_model_errors_keep_the_tier1_draft(error: Exception, code: str) -> None:
    class FailsSecond(ScriptedLLM):
        async def call(self, **kwargs: Any) -> LLMResult:
            if self.calls == 1:
                self.calls += 1
                raise error
            return await super().call(**kwargs)

    llm, stt = FailsSecond(INCOMPLETE), FakeTranscriber(SPOKEN)
    with structlog.testing.capture_logs() as logs:
        result = run(job(), deps(fetchers=fetchers(RICH), llm=llm, transcriber=stt))
    assert llm.calls == 2 and len(stt.calls) == 1
    assert result["tier"] == 1 and result["draft"]["is_recipe_complete"] is False
    assert result["needs_tier2"] is True
    failed = [x for x in logs if x["event"] == "tier2_structure_failed"]
    assert len(failed) == 1 and failed[0]["code"] == code
    assert SPOKEN not in json.dumps(logs, default=str)


def test_not_a_recipe_on_escalation_keeps_the_first_draft() -> None:
    llm = ScriptedLLM(INCOMPLETE, {**COMPLETE, "is_recipe": False})
    result = run(job(), deps(fetchers=fetchers(RICH), llm=llm, transcriber=FakeTranscriber()))
    assert result["tier"] == 1 and result["draft"]["is_recipe_complete"] is False


def test_unexpected_tier2_errors_are_not_swallowed() -> None:
    stt = FakeTranscriber(error=RuntimeError("boom"))
    with pytest.raises(RuntimeError):
        run(job(), deps(fetchers=fetchers(THIN), llm=ScriptedLLM(COMPLETE), transcriber=stt))


def test_youtube_with_captions_skips_audio() -> None:
    f = FakeFetchers(metadata("Soup", THIN, 120), transcript="we need tomatoes and onion")
    llm, stt = ScriptedLLM(INCOMPLETE), FakeTranscriber()
    result = run(job("youtube"), deps(fetchers=f, llm=llm, transcriber=stt))
    assert stt.calls == [] and result["tier"] == 1


def test_still_incomplete_after_tier2_parks_for_input_with_the_draft() -> None:
    llm, stt = ScriptedLLM(INCOMPLETE), FakeTranscriber(SPOKEN)
    result = asyncio.run(run_import(job(), deps(fetchers=fetchers(THIN), llm=llm, transcriber=stt)))
    assert isinstance(result, AwaitingInput)
    assert result.result["tier"] == 2 and result.result["needs_tier2"] is False
    assert result.result["needs_input"] is True
    assert result.result["draft"]["title"] == COMPLETE["title"]


def test_complete_tier2_draft_is_returned_without_parking() -> None:
    llm, stt = ScriptedLLM(COMPLETE), FakeTranscriber(SPOKEN)
    result = asyncio.run(run_import(job(), deps(fetchers=fetchers(THIN), llm=llm, transcriber=stt)))
    assert isinstance(result, dict) and result["tier"] == 2


def test_not_a_recipe_does_not_transcribe_when_text_is_sufficient() -> None:
    llm, stt = ScriptedLLM({**COMPLETE, "is_recipe": False}), FakeTranscriber()
    with pytest.raises(Exception, match="does not look like a recipe"):
        run(job(), deps(fetchers=fetchers(RICH), llm=llm, transcriber=stt))
    assert stt.calls == []


def test_logs_never_contain_the_audio_transcript() -> None:
    stt = FakeTranscriber(SPOKEN)
    with structlog.testing.capture_logs() as logs:
        run(job(), deps(fetchers=fetchers(THIN), llm=ScriptedLLM(COMPLETE), transcriber=stt))
    dump = json.dumps(logs, default=str)
    assert logs and "SPOKENWORDS" not in dump and "bananas" not in dump and "http" not in dump


def test_flag_off_builds_no_transcriber_and_flag_on_loads_no_model() -> None:
    off = Settings(_env_file=None, TIER2_ENABLED=False)  # type: ignore[call-arg]
    assert tier2_transcriber(off) is None
    get_transcriber.cache_clear()
    on = Settings(_env_file=None, TIER2_ENABLED=True)  # type: ignore[call-arg]
    assert callable(tier2_transcriber(on))
    stt = get_transcriber(on.WHISPER_MODEL, on.WHISPER_COMPUTE_TYPE, on.WHISPER_CPU_THREADS, None)
    assert stt._model is None  # lazy: nothing downloaded or loaded
    get_transcriber.cache_clear()
