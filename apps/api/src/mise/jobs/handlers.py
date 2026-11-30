"""Registry mapping job kind to an async handler. Real kinds are added by later issues."""

from collections.abc import Awaitable, Callable

from mise.jobs.errors import PermanentJobError, TransientJobError
from mise.jobs.queue import Job, JobResult

Handler = Callable[[Job], Awaitable[JobResult]]

HANDLERS: dict[str, Handler] = {}


def register(kind: str) -> Callable[[Handler], Handler]:
    def decorator(fn: Handler) -> Handler:
        HANDLERS[kind] = fn
        return fn

    return decorator


@register("noop")
async def noop(job: Job) -> JobResult:
    """Test kind. payload {"behavior": "transient" | "permanent"} makes it fail on purpose."""
    behavior = job.payload.get("behavior")
    if behavior == "transient":
        raise TransientJobError("noop transient failure")
    if behavior == "permanent":
        raise PermanentJobError("noop permanent failure")
    return {"ok": True}
