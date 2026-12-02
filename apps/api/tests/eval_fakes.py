"""Builders for eval result rows and runs, shared by the eval tests."""

from typing import Any

from mise.evals.models import CallStat, LinkResult, Outcome
from mise.evals.report import EvalRun, build_run


def link(
    link_id: str = "tt-01",
    outcome: Outcome = "usable",
    *,
    platform: str = "tiktok",
    recipe: bool = True,
    tier: int | None = 1,
    seconds: float = 10.0,
    predicted: list[str] | None = None,
    labels: list[str] | None = None,
    tp: int = 0,
    fp: int = 0,
    fn: int = 0,
    calls: list[CallStat] | None = None,
    **kw: Any,
) -> LinkResult:
    has_draft = outcome in ("usable", "needs_review")
    return LinkResult(
        id=link_id,
        platform=platform,
        expected_is_recipe=recipe,
        outcome=outcome,
        tier=tier if has_draft else None,
        predicted_names=predicted or [],
        labels=labels or [],
        strict_tp=tp,
        tp=tp,
        fp=fp,
        fn=fn,
        wall_seconds=seconds,
        calls=calls if calls is not None else [CallStat("save_recipe", seconds, "ok", 10, 20)],
        **kw,
    )


def run(
    label: str = "m3b",
    params: float = 3,
    links: list[LinkResult] | None = None,
    *,
    sha: str = "abc",
    host_label: str = "vm",
    plan_notes: list[float] | None = None,
) -> EvalRun:
    return build_run(
        label=label,
        model_params_b=params,
        served_model="model.gguf",
        started_at="2026-12-05T10:00:00+00:00",
        host={"label": host_label, "platform": "linux", "machine": "aarch64", "cpu_count": 4},
        config={"tier2": True, "llm_timeout_s": 180.0, "catalog": "none", "dataset_sha256": sha},
        links=links if links is not None else good_links(),
        plan_notes_seconds=plan_notes if plan_notes is not None else [5.0, 6.0],
    )


def good_links() -> list[LinkResult]:
    """Four usable recipes with perfect ingredients: every target met."""
    return [
        link(f"tt-0{i}", predicted=["a", "b"], labels=["a", "b"], tp=2, seconds=20.0)
        for i in range(1, 5)
    ]
