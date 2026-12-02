"""Plain data rows shared by the runner, metrics and report. A `LinkResult` is one JSON row.

Rows hold ids, outcomes, ingredient names and numbers only: never a caption, transcript, step
text or title.
"""

from dataclasses import dataclass, field
from typing import Literal

CallOutcome = Literal["ok", "schema_error", "timeout", "unavailable", "budget", "other"]
Outcome = Literal[
    "usable", "needs_review", "needs_paste", "not_a_recipe", "failed", "transient", "crashed"
]


@dataclass
class CallStat:
    name: str
    seconds: float
    outcome: CallOutcome
    tok_in: int = 0
    tok_out: int = 0


@dataclass
class LinkResult:
    id: str
    platform: str
    expected_is_recipe: bool
    outcome: Outcome
    error_code: str | None = None
    tier: int | None = None
    confidence: float | None = None
    needs_input: bool | None = None
    needs_tier2: bool | None = None
    is_recipe_complete: bool | None = None
    predicted_names: list[str] = field(default_factory=list)
    labels: list[str] = field(default_factory=list)
    strict_tp: int = 0
    tp: int = 0
    fp: int = 0
    fn: int = 0
    catalog_matched: int | None = None
    catalog_total: int | None = None
    wall_seconds: float = 0.0
    calls: list[CallStat] = field(default_factory=list)
