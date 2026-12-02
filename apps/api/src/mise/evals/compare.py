"""Pick the smallest model that meets the targets from several eval runs (JYR-24)."""

from collections.abc import Sequence
from dataclasses import dataclass, field

from mise.evals.report import EvalRun


@dataclass(frozen=True)
class Row:
    label: str
    params_b: float
    met: int
    missed: tuple[str, ...]
    pending: tuple[str, ...]
    usable_rate: float | None
    f1: float | None
    tier1_p50_s: float | None


@dataclass(frozen=True)
class Decision:
    pick: str | None
    provisional: bool
    rows: list[Row]
    reason: str
    warnings: list[str] = field(default_factory=list)


def _row(run: EvalRun) -> Row:
    return Row(
        label=run.label,
        params_b=run.model_params_b,
        met=sum(1 for t in run.targets if t.status == "met"),
        missed=tuple(t.metric for t in run.targets if t.status == "missed"),
        pending=tuple(t.metric for t in run.targets if t.status == "pending"),
        usable_rate=run.summary.usable_rate,
        f1=run.summary.ingredient_f1,
        tier1_p50_s=run.summary.tier1_p50_s,
    )


def _host_key(run: EvalRun) -> tuple[object, ...]:
    h = run.host
    return (h.get("label"), h.get("platform"), h.get("machine"), h.get("cpu_count"))


def decide(runs: Sequence[EvalRun]) -> Decision:
    rows = [_row(r) for r in runs]
    warnings: list[str] = []
    if len({r.config.get("dataset_sha256") for r in runs}) > 1:
        warnings.append("Runs used different dataset versions (sha256 differs); not comparable.")
    if len({_host_key(r) for r in runs}) > 1:
        warnings.append("Runs ran on different hosts; timings are not comparable.")
    if len({r.summary.n_links for r in runs}) > 1:
        warnings.append("Runs covered different numbers of links; rates are not comparable.")
    if len({bool(r.config.get("include_candidates")) for r in runs}) > 1:
        warnings.append("Some runs included unverified candidate links and some did not.")
    if not rows:
        return Decision(None, False, rows, "No runs to compare.", warnings)
    off_vm = [r.label for r in runs if not r.on_vm]

    qualifying = [r for r in rows if not r.missed]
    if qualifying:
        best = min(
            qualifying, key=lambda r: (r.params_b, r.tier1_p50_s is None, r.tier1_p50_s or 0)
        )
        provisional = bool(best.pending) or bool(off_vm)
        reason = f"{best.label} is the smallest model ({best.params_b:g}B) that misses no target."
        if provisional:
            reason += " Provisional:"
            if best.pending:
                reason += f" no data yet for {', '.join(best.pending)}."
            if off_vm:
                reason += (
                    f" not every run was on the VM ({', '.join(off_vm)}), so timings are not "
                    "comparable to the target."
                )
        return Decision(best.label, provisional, rows, reason, warnings)

    closest = max(rows, key=lambda r: (r.met, r.usable_rate or 0.0))
    reason = (
        f"No model meets every target. Closest: {closest.label} "
        f"({closest.met} met; missed {', '.join(closest.missed)})."
    )
    return Decision(None, False, rows, reason, warnings)


def _pct(v: float | None) -> str:
    return "n/a" if v is None else f"{v * 100:.1f}%"


def _num(v: float | None, digits: int) -> str:
    return "n/a" if v is None else f"{v:.{digits}f}"


def render_decision(d: Decision) -> str:
    verdict = "no pick" if d.pick is None else d.pick + (" (provisional)" if d.provisional else "")
    out = [
        "# Extraction model decision",
        "",
        f"**Pick: {verdict}**",
        "",
        d.reason,
        "",
    ]
    if d.warnings:
        out += [f"> Warning: {w}" for w in d.warnings] + [""]
    out += [
        "| Run | Params (B) | Targets met | Missed | Pending | Usable | F1 | Tier 1 p50 (s) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in d.rows:
        out.append(
            f"| {r.label} | {r.params_b:g} | {r.met} | {', '.join(r.missed) or '-'} | "
            f"{', '.join(r.pending) or '-'} | {_pct(r.usable_rate)} | {_num(r.f1, 3)} | "
            f"{_num(r.tier1_p50_s, 1)} |"
        )
    return "\n".join(out) + "\n"
