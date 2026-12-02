"""Pure metric functions for the extraction eval: name matching, F1, percentiles, targets."""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from mise.evals.models import LinkResult
from mise.recipes.canonicalize import lookup_keys, normalize, singularize

# JYR-24 acceptance targets.
TARGET_VALID_JSON = 1.0
TARGET_USABLE = 0.75
TARGET_F1 = 0.85
TARGET_TIER1_P50_S = 60.0
TARGET_PLAN_NOTES_P50_S = 15.0

DRAFT_OUTCOMES = ("usable", "needs_review")
EXCLUDED_CALL_OUTCOMES = ("timeout", "unavailable", "budget")


def split_synonyms(name: str) -> list[str]:
    return [s.strip() for s in name.split("|") if s.strip()]


def name_keys(name: str) -> frozenset[str]:
    """Canonicalization lookup keys for a name; "a|b" is the union over its synonyms."""
    return frozenset(k for syn in split_synonyms(name) for k in lookup_keys(syn))


def _tokens(name: str) -> frozenset[str]:
    return frozenset(singularize(t) for t in normalize(name).split())


@dataclass(frozen=True)
class NameMatch:
    tp: int
    fp: int
    fn: int
    strict_tp: int


def match_names(predicted: Sequence[str], labels: Sequence[str]) -> NameMatch:
    """One-to-one matching in input order. Pass 1 is strict (shared lookup key); pass 2 is loose
    (all of a label synonym's singular words appear in the prediction)."""
    free = list(range(len(predicted)))
    unmatched_labels: list[int] = []
    strict = 0
    for li, label in enumerate(labels):
        lkeys = name_keys(label)
        hit = next((p for p in free if name_keys(predicted[p]) & lkeys), None)
        if hit is None:
            unmatched_labels.append(li)
        else:
            free.remove(hit)
            strict += 1
    loose = 0
    for li in unmatched_labels:
        wanted = [t for t in (_tokens(s) for s in split_synonyms(labels[li])) if t]
        hit = next((p for p in free if any(w <= _tokens(predicted[p]) for w in wanted)), None)
        if hit is not None:
            free.remove(hit)
            loose += 1
    tp = strict + loose
    return NameMatch(tp=tp, fp=len(predicted) - tp, fn=len(labels) - tp, strict_tp=strict)


def prf(tp: int, fp: int, fn: int) -> tuple[float | None, float | None, float | None]:
    p = tp / (tp + fp) if tp + fp else None
    r = tp / (tp + fn) if tp + fn else None
    f1 = 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None
    return p, r, f1


def percentile(xs: Sequence[float], q: float) -> float | None:
    """Linear-interpolation percentile, q in [0, 1]. None for no samples."""
    if not xs:
        return None
    s = sorted(xs)
    pos = (len(s) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


@dataclass(frozen=True)
class Summary:
    n_links: int
    n_recipe: int
    n_nonrecipe: int
    outcome_counts: dict[str, int]
    n_calls: int
    n_schema_errors: int
    n_calls_excluded: int
    valid_json_rate: float | None
    usable_count: int
    usable_rate: float | None
    usable_by_platform: dict[str, float | None]
    f1_links: int
    ingredient_precision: float | None
    ingredient_recall: float | None
    ingredient_f1: float | None
    ingredient_strict_f1: float | None
    tier1_n: int
    tier1_p50_s: float | None
    tier1_p90_s: float | None
    tier2_n: int
    tier2_p50_s: float | None
    nonrecipe_rejection_rate: float | None
    false_usable_nonrecipe: int
    catalog_match_rate: float | None
    tokens_in: int
    tokens_out: int


def is_scored(link: LinkResult) -> bool:
    """Counts toward ingredient P/R/F1: a labelled recipe link that produced a draft."""
    return link.expected_is_recipe and bool(link.labels) and link.outcome in DRAFT_OUTCOMES


def summarize(links: Sequence[LinkResult]) -> Summary:
    recipes = [lk for lk in links if lk.expected_is_recipe]
    nonrecipes = [lk for lk in links if not lk.expected_is_recipe]
    calls = [c for lk in links for c in lk.calls]
    ok = sum(1 for c in calls if c.outcome == "ok")
    bad = sum(1 for c in calls if c.outcome == "schema_error")

    by_platform: dict[str, float | None] = {}
    for platform in sorted({lk.platform for lk in recipes}):
        group = [lk for lk in recipes if lk.platform == platform]
        by_platform[platform] = sum(1 for lk in group if lk.outcome == "usable") / len(group)

    scored = [lk for lk in links if is_scored(lk)]
    p, r, f1 = prf(
        sum(lk.tp for lk in scored), sum(lk.fp for lk in scored), sum(lk.fn for lk in scored)
    )
    strict_f1 = prf(
        sum(lk.strict_tp for lk in scored),
        sum(len(lk.predicted_names) - lk.strict_tp for lk in scored),
        sum(len(lk.labels) - lk.strict_tp for lk in scored),
    )[2]

    drafts = [lk for lk in links if lk.outcome in DRAFT_OUTCOMES]
    # Tier 1 latency is about the model: links that made no model call (JSON-LD pages) are out.
    t1 = [lk.wall_seconds for lk in drafts if lk.tier == 1 and lk.calls]
    t2 = [lk.wall_seconds for lk in drafts if lk.tier == 2]
    cat = [lk for lk in links if lk.catalog_total]
    cat_total = sum(lk.catalog_total or 0 for lk in cat)
    counts: dict[str, int] = {}
    for lk in links:
        counts[lk.outcome] = counts.get(lk.outcome, 0) + 1
    usable = sum(1 for lk in recipes if lk.outcome == "usable")
    return Summary(
        n_links=len(links),
        n_recipe=len(recipes),
        n_nonrecipe=len(nonrecipes),
        outcome_counts=dict(sorted(counts.items())),
        n_calls=len(calls),
        n_schema_errors=bad,
        n_calls_excluded=sum(1 for c in calls if c.outcome in EXCLUDED_CALL_OUTCOMES),
        valid_json_rate=ok / (ok + bad) if ok + bad else None,
        usable_count=usable,
        usable_rate=usable / len(recipes) if recipes else None,
        usable_by_platform=by_platform,
        f1_links=len(scored),
        ingredient_precision=p,
        ingredient_recall=r,
        ingredient_f1=f1,
        ingredient_strict_f1=strict_f1,
        tier1_n=len(t1),
        tier1_p50_s=percentile(t1, 0.5),
        tier1_p90_s=percentile(t1, 0.9),
        tier2_n=len(t2),
        tier2_p50_s=percentile(t2, 0.5),
        nonrecipe_rejection_rate=(
            sum(1 for lk in nonrecipes if lk.outcome == "not_a_recipe") / len(nonrecipes)
            if nonrecipes
            else None
        ),
        false_usable_nonrecipe=sum(1 for lk in nonrecipes if lk.outcome == "usable"),
        catalog_match_rate=(
            sum(lk.catalog_matched or 0 for lk in cat) / cat_total if cat_total else None
        ),
        tokens_in=sum(c.tok_in for c in calls),
        tokens_out=sum(c.tok_out for c in calls),
    )


TargetStatus = Literal["met", "missed", "pending"]


@dataclass(frozen=True)
class TargetCheck:
    metric: str
    value: float | None
    target: str
    status: TargetStatus
    note: str = ""


def _check(
    metric: str, value: float | None, target: str, ok: bool | None, note: str = ""
) -> TargetCheck:
    status: TargetStatus = "pending" if ok is None else ("met" if ok else "missed")
    return TargetCheck(metric, value, target, status, note)


def _at_least(v: float | None, t: float) -> bool | None:
    return None if v is None else v >= t - 1e-9


def _at_most(v: float | None, t: float) -> bool | None:
    return None if v is None else v <= t


def check_targets(
    summary: Summary, plan_notes_p50: float | None, *, on_vm: bool = True
) -> list[TargetCheck]:
    return [
        _check(
            "valid_json_rate",
            summary.valid_json_rate,
            "= 100%",
            _at_least(summary.valid_json_rate, TARGET_VALID_JSON),
        ),
        _check(
            "usable_rate",
            summary.usable_rate,
            ">= 75%",
            _at_least(summary.usable_rate, TARGET_USABLE),
        ),
        _check(
            "ingredient_f1",
            summary.ingredient_f1,
            ">= 0.85",
            _at_least(summary.ingredient_f1, TARGET_F1),
        ),
        _check(
            "tier1_p50_s",
            summary.tier1_p50_s,
            "<= 60 s",
            _at_most(summary.tier1_p50_s, TARGET_TIER1_P50_S),
            "" if on_vm else "measured off the VM; not comparable to the target",
        ),
        _check(
            "plan_notes_p50_s",
            plan_notes_p50,
            "<= 15 s",
            _at_most(plan_notes_p50, TARGET_PLAN_NOTES_P50_S),
            "" if plan_notes_p50 is not None else "plan-notes probe not wired yet (JYR-32)",
        ),
    ]
