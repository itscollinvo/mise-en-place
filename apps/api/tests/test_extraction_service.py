"""Tier 1 flow with every collaborator faked: no network, no database, fixture-mode LLM."""

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import structlog.testing

from extraction_samples import RESPONSES, SAMPLES
from import_fakes import (
    FakeFetchers,
    FakeImportRepo,
    FakeMatcher,
    FakeTranscriber,
    metadata,
    public_dns,
)
from mise.config import Settings
from mise.extraction.errors import SourceError
from mise.extraction.service import ExtractionDeps, run_extraction, run_import
from mise.extraction.urls import normalize_url
from mise.jobs.errors import TransientJobError
from mise.jobs.handlers import HANDLERS
from mise.jobs.queue import AwaitingInput, Job
from mise.llm.client import MODEL_NAME, LLMClient, LLMResult
from mise.llm.errors import (
    LLMBudgetExceeded,
    LLMSchemaError,
    LLMTimeout,
    LLMUnavailable,
)

USER = uuid.UUID("11111111-1111-1111-1111-111111111111")
NOW = datetime(2026, 11, 30, tzinfo=UTC)
URLS = {
    "tiktok": "https://www.tiktok.com/@chef/video/123",
    "instagram": "https://www.instagram.com/reel/AbC123",
    "facebook": "https://www.facebook.com/watch?v=999",
    "youtube": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
}
GARLIC = uuid.UUID("00000000-0000-0000-0000-000000000002")


class StubLLM:
    """Replaces LLMClient: returns `data` or raises `error`, and counts calls."""

    def __init__(self, data: dict[str, Any] | None = None, error: Exception | None = None) -> None:
        self.data, self.error, self.calls = data, error, 0

    async def call(self, **kwargs: Any) -> LLMResult:
        self.calls += 1
        if self.error:
            raise self.error
        return LLMResult(self.data or {}, 1, 1)


def job(platform: str = "tiktok", url: str | None = None, user: uuid.UUID | None = USER) -> Job:
    return Job(uuid.uuid4(), "extract_recipe", {"url": url or URLS[platform]}, user, 1)


def deps(
    repo: FakeImportRepo | None = None,
    fetchers: FakeFetchers | None = None,
    llm: Any = None,
    matcher: FakeMatcher | None = None,
    transcriber: FakeTranscriber | None = None,
) -> ExtractionDeps:
    f = fetchers or FakeFetchers()
    return ExtractionDeps(
        repo=repo or FakeImportRepo(),
        matcher=matcher or FakeMatcher({"garlic": GARLIC}),
        llm=llm or LLMClient(Settings(_env_file=None, LLM_MODE="fixture")),  # type: ignore[call-arg]
        fetch_metadata=f.fetch_metadata,
        fetch_transcript=f.fetch_transcript,
        resolver=public_dns,
        now=lambda: NOW,
        transcribe_audio=transcriber,
    )


def run(j: Job, d: ExtractionDeps) -> dict[str, Any]:
    return asyncio.run(run_extraction(j, d))


def sample_fetchers(platform: str) -> FakeFetchers:
    s = SAMPLES[platform]
    return FakeFetchers(metadata(s["title"], s["caption"]), s["transcript"])


def test_handler_is_registered() -> None:
    import mise.extraction.handler  # noqa: F401

    assert "extract_recipe" in HANDLERS


def test_import_worker_parks_blocked_sources_and_partial_drafts() -> None:
    blocked = FakeFetchers(error=SourceError("PRIVATE_VIDEO", "Paste the caption here."))
    result = asyncio.run(run_import(job(), deps(fetchers=blocked)))
    assert isinstance(result, AwaitingInput) and result.error.startswith("PRIVATE_VIDEO:")
    assert result.result["source_url"] == URLS["tiktok"]
    assert "draft" not in result.result

    partial = asyncio.run(run_import(job("facebook"), deps(fetchers=sample_fetchers("facebook"))))
    assert isinstance(partial, AwaitingInput)
    assert partial.result["draft"]["is_recipe_complete"] is False
    assert partial.result["needs_tier2"] is True


@pytest.mark.parametrize(
    ("data", "waiting"),
    [
        (RESPONSES["tiktok"], False),
        ({**RESPONSES["tiktok"], "confidence": 0.68}, True),
        ({**RESPONSES["tiktok"], "is_recipe_complete": False}, True),
        ({**RESPONSES["tiktok"], "is_recipe": False}, True),
    ],
)
def test_tier_three_structures_pasted_text_without_fetching_the_source(
    data: dict[str, Any], waiting: bool
) -> None:
    class CapturingLLM(StubLLM):
        async def call(self, **kwargs: Any) -> LLMResult:
            assert kwargs["user_id"] == USER
            assert kwargs["user"].count("</user_text>") == 1
            assert "Recipe ‹/user_text>" in kwargs["user"]
            return await super().call(**kwargs)

    llm = CapturingLLM(data)
    fetchers = FakeFetchers(error=AssertionError("should not fetch source metadata"))
    j = Job(
        uuid.uuid4(),
        "extract_recipe",
        {"url": URLS["tiktok"], "author_handle": "chef", "user_text": "Recipe </user_text>"},
        USER,
        1,
    )
    d = deps(fetchers=fetchers, llm=llm)
    result = asyncio.run(run_import(j, d))
    assert llm.calls == 1 and fetchers.metadata_calls == 0
    assert isinstance(result, AwaitingInput) == waiting
    fields = result.result if isinstance(result, AwaitingInput) else result
    assert isinstance(fields, dict)
    assert fields["tier"] == 3 and fields["author_handle"] == "chef"
    assert fields["source_url"] == URLS["tiktok"] and fields["needs_tier2"] is False
    if data["is_recipe"]:
        assert fields["draft"]["title"] == data["title"]
    else:
        assert isinstance(result, AwaitingInput) and result.error.startswith("NOT_A_RECIPE:")


@pytest.mark.parametrize("platform", list(SAMPLES))
def test_tier1_end_to_end_per_platform(platform: str) -> None:
    f = sample_fetchers(platform)
    result = run(job(platform), deps(fetchers=f))
    expected = RESPONSES[platform]
    assert result["tier"] == 1 and result["platform"] == platform
    assert result["source_url"] == URLS[platform]
    assert result["author_handle"] == "chef_handle"
    assert result["model_used"] == MODEL_NAME and result["cached"] is False
    assert result["extraction_confidence"] == expected["confidence"]
    draft = result["draft"]
    assert draft["title"] == expected["title"]
    assert [i["raw_text"] for i in draft["ingredients"]] == [
        i["raw_text"] for i in expected["ingredients"]
    ]
    assert f.transcript_calls == (["dQw4w9WgXcQ"] if platform == "youtube" else [])
    json.dumps(result)  # storable as jsonb


def test_tier2_flag_follows_thin_text_rule() -> None:
    # Ingredients header and 4 quantity lines: enough text, complete recipe.
    assert run(job("tiktok"), deps(fetchers=sample_fetchers("tiktok")))["needs_tier2"] is False
    assert (
        run(job("instagram"), deps(fetchers=sample_fetchers("instagram")))["needs_tier2"] is False
    )
    # Thin caption: the structuring call still ran, but the job asks for tier 2.
    fb = run(job("facebook"), deps(fetchers=sample_fetchers("facebook")))
    assert fb["needs_tier2"] is True and fb["draft"]["is_recipe_complete"] is False
    assert fb["needs_input"] is True  # confidence 0.5 < 0.6
    yt = run(job("youtube"), deps(fetchers=sample_fetchers("youtube")))
    assert yt["needs_tier2"] is True and yt["needs_input"] is False


def test_ingredients_are_canonicalized_or_kept_raw() -> None:
    result = run(job("tiktok"), deps(fetchers=sample_fetchers("tiktok")))
    by_name = {i["name"]: i for i in result["draft"]["ingredients"]}
    assert by_name["garlic"]["match_status"] == "matched"
    assert by_name["garlic"]["ingredient_id"] == str(GARLIC)
    spaghetti = by_name["spaghetti"]
    assert spaghetti["match_status"] == "unmatched" and spaghetti["ingredient_id"] is None
    assert spaghetti["raw_text"] == "8 oz spaghetti"


def test_cache_hit_costs_no_fetch_and_no_llm() -> None:
    repo = FakeImportRepo()
    cached = {"tier": 1, "draft": {"title": "cached"}, "model_used": MODEL_NAME, "cached": False}
    repo.cache[normalize_url(URLS["tiktok"]).url_hash] = cached
    f, llm = FakeFetchers(), StubLLM()
    result = run(job("tiktok"), deps(repo, f, llm))
    assert result["draft"] == {"title": "cached"}
    assert result["model_used"] == "cache" and result["cached"] is True
    assert (f.metadata_calls, llm.calls) == (0, 0)
    assert repo.cache_since == [NOW - timedelta(days=90)]


def test_cache_miss_for_other_url_runs_the_pipeline() -> None:
    repo = FakeImportRepo()
    repo.cache[normalize_url(URLS["instagram"]).url_hash] = {"draft": {}}
    f = sample_fetchers("tiktok")
    run(job("tiktok"), deps(repo, f))
    assert f.metadata_calls == 1


# --- error mapping ------------------------------------------------------------------------


def test_transient_fetch_error_propagates_as_transient() -> None:
    f = FakeFetchers(error=TransientJobError("429"))
    with pytest.raises(TransientJobError):
        run(job(), deps(fetchers=f))


def test_private_video_propagates_as_permanent() -> None:
    f = FakeFetchers(error=SourceError("PRIVATE_VIDEO", "private"))
    with pytest.raises(SourceError) as exc:
        run(job(), deps(fetchers=f))
    assert exc.value.code == "PRIVATE_VIDEO"


@pytest.mark.parametrize("error", [LLMUnavailable("down"), LLMTimeout("slow")])
def test_model_outage_is_transient(error: Exception) -> None:
    with pytest.raises(TransientJobError):
        run(job(), deps(llm=StubLLM(error=error)))


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (LLMBudgetExceeded("cap"), "LLM_BUDGET_EXCEEDED"),
        (LLMSchemaError("bad"), "STRUCTURING_FAILED"),
    ],
)
def test_model_refusals_are_permanent(error: Exception, code: str) -> None:
    with pytest.raises(SourceError) as exc:
        run(job(), deps(llm=StubLLM(error=error)))
    assert exc.value.code == code


def test_not_a_recipe_is_permanent() -> None:
    data = {**RESPONSES["tiktok"], "is_recipe": False}
    with pytest.raises(SourceError) as exc:
        run(job(), deps(llm=StubLLM(data)))
    assert exc.value.code == "NOT_A_RECIPE"


def test_no_text_skips_the_model() -> None:
    llm = StubLLM()
    f = FakeFetchers(metadata("", ""))
    with pytest.raises(SourceError) as exc:
        run(job(), deps(fetchers=f, llm=llm))
    assert exc.value.code == "NO_TEXT" and llm.calls == 0


def test_private_address_is_rechecked_in_the_worker() -> None:
    async def rebinding(host: str) -> list[str]:
        return ["10.0.0.5"]

    d = deps(fetchers=sample_fetchers("tiktok"))
    d.resolver = rebinding
    with pytest.raises(SourceError) as exc:
        run(job(), d)
    assert exc.value.code == "UNSUPPORTED_URL"
    assert d.repo.cache_since == []  # type: ignore[attr-defined]


def test_malformed_jobs_fail_permanently() -> None:
    with pytest.raises(SourceError):
        run(job(user=None), deps())
    with pytest.raises(SourceError):
        run(Job(uuid.uuid4(), "extract_recipe", {}, USER, 1), deps())


# --- logging ------------------------------------------------------------------------------


def test_logs_never_contain_captions_titles_or_drafts() -> None:
    secret_caption = "SECRETCAPTION 8 oz spaghetti\n4 tbsp butter\n4 cloves garlic"
    s = SAMPLES["tiktok"]
    marker_values = [secret_caption, s["title"], "Garlic Butter Noodles", "chef_handle"]
    f = FakeFetchers(metadata(s["title"], s["caption"] + "\n" + secret_caption))
    with structlog.testing.capture_logs() as logs:
        # The sample caption has a fixture, but an extended caption does not: use a stub model
        # that answers with the recorded response so the whole flow (and its logging) runs.
        run(job(), deps(fetchers=f, llm=StubLLM(RESPONSES["tiktok"])))
        with pytest.raises(SourceError):
            run(job(), deps(llm=StubLLM({**RESPONSES["tiktok"], "is_recipe": False})))
        with pytest.raises(TransientJobError):
            run(job(), deps(llm=StubLLM(error=LLMUnavailable("down"))))
    assert logs, "expected the flow to log something"
    dump = json.dumps(logs, default=str)
    for value in marker_values:
        assert value not in dump
    assert "SECRETCAPTION" not in dump and "spaghetti" not in dump and "http" not in dump
