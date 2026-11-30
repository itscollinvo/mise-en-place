"""Registry mapping job kind to an async handler. Real kinds are added by later issues."""

from collections.abc import Awaitable, Callable
from typing import Any

from mise.jobs.errors import PermanentJobError, TransientJobError
from mise.jobs.queue import Job

Handler = Callable[[Job], Awaitable[dict[str, Any] | None]]

HANDLERS: dict[str, Handler] = {}


def register(kind: str) -> Callable[[Handler], Handler]:
    def decorator(fn: Handler) -> Handler:
        HANDLERS[kind] = fn
        return fn

    return decorator


@register("noop")
async def noop(job: Job) -> dict[str, Any] | None:
    """Test kind. payload {"behavior": "transient" | "permanent"} makes it fail on purpose."""
    behavior = job.payload.get("behavior")
    if behavior == "transient":
        raise TransientJobError("noop transient failure")
    if behavior == "permanent":
        raise PermanentJobError("noop permanent failure")
    return {"ok": True}
