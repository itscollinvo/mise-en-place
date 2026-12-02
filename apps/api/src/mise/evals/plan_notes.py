"""The plan-notes latency probe (target: p50 <= 15 s). A stub until JYR-32 lands the real call."""

import time
from collections.abc import Awaitable, Callable

from mise.config import Settings

PlanNotesProbe = Callable[[], Awaitable[None]]


def load_probe(settings: Settings) -> PlanNotesProbe | None:
    """A callable that runs one plan-notes model call, or None while the call does not exist.

    TODO(JYR-32): wire this to the plan-notes call once JYR-32 is merged. Use a fixed invented
    plan with no allergies, diet or dislikes, so the probe never carries user data.
    """
    return None


async def measure(probe: PlanNotesProbe, runs: int) -> list[float]:
    """Wall-clock seconds for each of `runs` sequential probe calls."""
    samples: list[float] = []
    for _ in range(runs):
        started = time.perf_counter()
        await probe()
        samples.append(time.perf_counter() - started)
    return samples
