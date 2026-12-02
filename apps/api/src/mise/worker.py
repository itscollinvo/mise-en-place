"""Job worker: `python -m mise.worker` (SSD 4.5).

Polls `jobs` every second when idle, wakes early on LISTEN jobs_new, runs up to two jobs at once
as asyncio tasks, and on SIGTERM/SIGINT finishes the jobs in flight and exits.

Logs carry only a short job id, the kind and the attempt number. Never log payloads or user ids.
"""

import asyncio
import contextlib
import os
import signal
import socket
import sys
import uuid
from collections.abc import Mapping
from typing import Any

import asyncpg
from sqlalchemy.engine import make_url

import mise.extraction.handler  # noqa: F401  (registers the extract_recipe handler)
import mise.planner.handler  # noqa: F401  (registers the generate_plan handler)
from mise.config import get_settings
from mise.db.engine import get_sessionmaker
from mise.jobs.errors import PermanentJobError, TransientJobError
from mise.jobs.handlers import HANDLERS, Handler
from mise.jobs.queue import Job, JobQueue, PgJobQueue
from mise.jobs.rules import truncate_error
from mise.log import configure_logging, get_logger

log = get_logger("mise.worker")

POLL_INTERVAL_SECONDS = 1.0
CONCURRENCY = 2
JOB_TIMEOUT_SECONDS = 420.0  # keep below the 480 s lease; fits a Tier 2 job
RECLAIM_INTERVAL_SECONDS = 30.0


def short_id(value: uuid.UUID) -> str:
    return str(value)[:8]


class Worker:
    def __init__(
        self,
        queue: JobQueue,
        handlers: Mapping[str, Handler] | None = None,
        worker_id: str | None = None,
        concurrency: int = CONCURRENCY,
        poll_interval: float = POLL_INTERVAL_SECONDS,
        job_timeout: float = JOB_TIMEOUT_SECONDS,
        reclaim_interval: float = RECLAIM_INTERVAL_SECONDS,
    ) -> None:
        self.queue = queue
        self.handlers = HANDLERS if handlers is None else handlers
        self.worker_id = worker_id or f"{socket.gethostname()}-{os.getpid()}"
        self.concurrency = concurrency
        self.poll_interval = poll_interval
        self.job_timeout = job_timeout
        self.reclaim_interval = reclaim_interval
        self.wake = asyncio.Event()
        self._stopping = asyncio.Event()

    def stop(self) -> None:
        """Ask the loop to exit once in-flight jobs finish."""
        self._stopping.set()
        self.wake.set()

    @property
    def stop_event(self) -> asyncio.Event:
        return self._stopping

    @property
    def stopping(self) -> bool:
        return self._stopping.is_set()

    async def run(self) -> None:
        log.info("worker_started", worker=self.worker_id, concurrency=self.concurrency)
        slots = [asyncio.create_task(self._slot()) for _ in range(self.concurrency)]
        reclaimer = asyncio.create_task(self._reclaim_loop())
        try:
            await asyncio.gather(*slots)
        finally:
            reclaimer.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reclaimer
        log.info("worker_stopped", worker=self.worker_id)

    async def _slot(self) -> None:
        while not self.stopping:
            try:
                job = await self.queue.claim_next(self.worker_id)
            except Exception as exc:  # DB hiccup: keep the worker alive
                log.warning("claim_error", error_type=type(exc).__name__)
                job = None
            if job is None:
                await self._idle()
                continue
            await self.process(job)

    async def _idle(self) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.wake.wait(), self.poll_interval)
        self.wake.clear()

    async def _reclaim_loop(self) -> None:
        while not self.stopping:
            try:
                requeued, failed = await self.queue.reclaim_expired()
                if requeued or failed:
                    log.warning("leases_reclaimed", requeued=requeued, failed=failed)
            except Exception as exc:
                log.warning("reclaim_error", error_type=type(exc).__name__)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stopping.wait(), self.reclaim_interval)

    async def process(self, job: Job) -> None:
        jid = short_id(job.id)
        log.info("job_claimed", job=jid, kind=job.kind, attempt=job.attempts)
        try:
            handler = self.handlers.get(job.kind)
            if handler is None:
                raise PermanentJobError(f"no handler for kind {job.kind}")
            result = await asyncio.wait_for(handler(job), self.job_timeout)
        except TimeoutError:
            await self._fail(job, "job timed out", permanent=False)
        except TransientJobError as exc:
            await self._fail(job, f"{type(exc).__name__}: {exc}", permanent=False)
        except PermanentJobError as exc:
            await self._fail(job, f"{type(exc).__name__}: {exc}", permanent=True)
        except Exception as exc:
            # Unexpected dependency exceptions can include SQL parameters or pasted text.
            await self._fail(job, type(exc).__name__, permanent=True)
        else:
            try:
                await self.queue.complete(job.id, result, claimed_at=job.claimed_at)
                log.info("job_completed", job=jid, kind=job.kind)
            except Exception as exc:
                log.error("complete_error", job=jid, error_type=type(exc).__name__)

    async def _fail(self, job: Job, error: str, permanent: bool) -> None:
        jid = short_id(job.id)
        try:
            outcome = await self.queue.fail(
                job.id, truncate_error(error), permanent, claimed_at=job.claimed_at
            )
        except Exception as exc:
            log.error("fail_error", job=jid, error_type=type(exc).__name__)
            return
        if outcome == "ignored":
            return
        event = "job_retried" if outcome == "retried" else "job_failed"
        log.warning(
            event,
            job=jid,
            kind=job.kind,
            attempt=job.attempts,
            permanent=permanent,
            error_type=error.split(":", 1)[0],
        )


def _listen_dsn(url: str) -> str:
    """asyncpg wants a plain postgresql:// DSN."""
    parsed = make_url(url).set(drivername="postgresql")
    return parsed.render_as_string(hide_password=False)


async def listen_for_jobs(dsn: str, wake: asyncio.Event, stop: asyncio.Event) -> None:
    """Hold a raw asyncpg connection on LISTEN jobs_new; reconnect on failure.

    Needs a direct or session-mode connection (not a transaction-mode pooler). If it cannot connect
    the worker still works by polling.
    """

    def on_notify(*_args: Any) -> None:
        wake.set()

    while not stop.is_set():
        conn: asyncpg.Connection | None = None
        try:
            conn = await asyncpg.connect(dsn)
            await conn.add_listener("jobs_new", on_notify)
            log.info("listening", channel="jobs_new")
            while not stop.is_set() and not conn.is_closed():
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), 5.0)
        except Exception as exc:
            log.warning("listen_error", error_type=type(exc).__name__)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), 5.0)
        finally:
            if conn is not None and not conn.is_closed():
                with contextlib.suppress(Exception):
                    await conn.close(timeout=2)


def _install_signal_handlers(worker: Worker) -> None:
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, worker.stop)
        except NotImplementedError:  # Windows event loops
            signal.signal(sig, lambda *_: loop.call_soon_threadsafe(worker.stop))


async def amain() -> int:
    configure_logging()
    dsn = get_settings().DATABASE_URL
    if not dsn:
        log.error("database_not_configured")
        return 1
    worker = Worker(PgJobQueue(get_sessionmaker()))
    _install_signal_handlers(worker)
    listener = asyncio.create_task(
        listen_for_jobs(_listen_dsn(dsn), worker.wake, worker.stop_event)
    )
    try:
        await worker.run()
    finally:
        worker.stop()
        await listener
    return 0


def main() -> int:
    return asyncio.run(amain())


if __name__ == "__main__":
    sys.exit(main())
