"""Default weights for the weekly planner objective (SSD 6.4)."""

from dataclasses import dataclass


@dataclass(frozen=True)
class PlannerWeights:
    variety: int = 10
    leftover: int = 8
    share: int = 4
    pantry: int = 3
    cost: int = 1
    waste: int = 2
    preference: int = 2


DEFAULT_WEIGHTS = PlannerWeights()
