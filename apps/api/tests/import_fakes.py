"""In-memory fakes for the extraction tests: repo, ingredient matcher, DNS, yt-dlp, transcripts."""

import uuid
from collections.abc import Sequence
from datetime import date, datetime
from typing import Any

from mise.db.imports import JobRow
from mise.extraction.ytdlp import VideoMetadata
from mise.recipes.canonicalize import Candidate

PUBLIC_IP = "93.184.216.34"


async def public_dns(host: str) -> list[str]:
    return [PUBLIC_IP]


class FakeImportRepo:
    def __init__(self) -> None:
        self.jobs: dict[uuid.UUID, tuple[uuid.UUID, JobRow]] = {}  # id -> (owner, row)
        self.cache: dict[str, dict[str, Any]] = {}
        self.counts: dict[tuple[uuid.UUID, date], int] = {}
        self.cache_since: list[datetime] = []

    async def find_cached_result(self, url_hash: str, since: datetime) -> dict[str, Any] | None:
        self.cache_since.append(since)
        return self.cache.get(url_hash)

    async def try_consume_import(self, user_id: uuid.UUID, day: date, limit: int) -> bool:
        used = self.counts.get((user_id, day), 0)
        if used >= limit:
            return False
        self.counts[(user_id, day)] = used + 1
        return True

    async def refund_import(self, user_id: uuid.UUID, day: date) -> None:
        self.counts[(user_id, day)] = max(self.counts.get((user_id, day), 0) - 1, 0)

    async def create_succeeded_job(
        self, user_id: uuid.UUID, payload: dict[str, Any], result: dict[str, Any]
    ) -> uuid.UUID:
        jid = uuid.uuid4()
        self.jobs[jid] = (user_id, JobRow(jid, "succeeded", result, None))
        return jid

    async def get_job(self, user_id: uuid.UUID, job_id: uuid.UUID) -> JobRow | None:
        entry = self.jobs.get(job_id)
        return entry[1] if entry and entry[0] == user_id else None

    def add_job(self, owner: uuid.UUID, row: JobRow) -> None:
        self.jobs[row.id] = (owner, row)


class FakeMatcher:
    def __init__(self, exact: dict[str, uuid.UUID] | None = None) -> None:
        self.exact = exact or {}

    async def find_exact(self, keys: Sequence[str]) -> dict[str, uuid.UUID]:
        return {k: v for k, v in self.exact.items() if k in keys}

    async def find_similar(self, name: str, limit: int = 5) -> list[Candidate]:
        return []


def metadata(
    title: str = "Garlic butter noodles",
    description: str = "caption",
    duration: int | None = 30,
) -> VideoMetadata:
    return VideoMetadata(title, description, "chef_handle", duration, [])


class FakeFetchers:
    """Counts calls and replays canned metadata and transcript (or raises `error`)."""

    def __init__(
        self,
        meta: VideoMetadata | None = None,
        transcript: str | None = None,
        error: Exception | None = None,
    ) -> None:
        self.meta = meta or metadata()
        self.transcript = transcript
        self.error = error
        self.metadata_calls = 0
        self.transcript_calls: list[str] = []

    async def fetch_metadata(self, url: str) -> VideoMetadata:
        self.metadata_calls += 1
        if self.error:
            raise self.error
        return self.meta

    async def fetch_transcript(self, video_id: str) -> str | None:
        self.transcript_calls.append(video_id)
        return self.transcript


class FakeTranscriber:
    """Replaces the Tier 2 audio transcriber: canned text (or raises `error`) and a call log."""

    def __init__(self, text: str = "spoken words", error: Exception | None = None) -> None:
        self.text = text
        self.error = error
        self.calls: list[str] = []

    async def __call__(self, url: str) -> str:
        self.calls.append(url)
        if self.error:
            raise self.error
        return self.text
