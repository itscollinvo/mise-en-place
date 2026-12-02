"""One eval run as a JSON file plus a readable Markdown report.

Rows carry ids, outcomes, ingredient names and numbers only: no captions, transcripts or text
from the model beyond ingredient names.
"""

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from mise.evals.metrics import (
    Summary,
    TargetCheck,
    check_targets,
    is_scored,
    percentile,
    prf,
    summarize,
)
from mise.evals.models import CallStat, LinkResult

SCHEMA_VERSION = 1


@dataclass
class EvalRun:
    schema_version: int
    label: str
    model_params_b: float
    served_model: str | None
    started_at: str  # ISO 8601, UTC
    host: dict[str, Any]
    config: dict[str, Any]
    links: list[LinkResult]
    summary: Summary
    targets: list[TargetCheck]
    plan_notes_seconds: list[float] = field(default_factory=list)

    @property
    def on_vm(self) -> bool:
        return str(self.host.get("label", "")).lower() == "vm"


def build_run(
    *,
    label: str,
    model_params_b: float,
    served_model: str | None,
    started_at: str,
    host: dict[str, Any],
    config: dict[str, Any],
    links: list[LinkResult],
    plan_notes_seconds: list[float],
) -> EvalRun:
    summary = summarize(links)
    on_vm = str(host.get("label", "")).lower() == "vm"
    targets = check_targets(summary, percentile(plan_notes_seconds, 0.5), on_vm=on_vm)
    return EvalRun(
        SCHEMA_VERSION,
        label,
        model_params_b,
        served_model,
        started_at,
        host,
        config,
        links,
        summary,
        targets,
        plan_notes_seconds,
    )


def to_json(run: EvalRun) -> str:
    return json.dumps(asdict(run), indent=2, ensure_ascii=False) + "\n"


def from_json(text: str) -> EvalRun:
    """Rebuild a run; the summary and targets are recomputed from the link rows."""
    raw = json.loads(text)
    if raw.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"unsupported eval result schema_version {raw.get('schema_version')!r}")
    links = [
        LinkResult(**{**row, "calls": [CallStat(**c) for c in row.get("calls", [])]})
        for row in raw["links"]
    ]
    return build_run(
        label=raw["label"],
        model_params_b=raw["model_params_b"],
        served_model=raw["served_model"],
        started_at=raw["started_at"],
        host=raw["host"],
        config=raw["config"],
        links=links,
        plan_notes_seconds=raw.get("plan_notes_seconds", []),
    )


def _pct(v: float | None) -> str:
    return "n/a" if v is None else f"{v * 100:.1f}%"


def _num(v: float | None, digits: int = 2) -> str:
    return "n/a" if v is None else f"{v:.{digits}f}"


def _value(t: TargetCheck) -> str:
    if t.metric.endswith("_rate"):
        return _pct(t.value)
    return _num(t.value, 3 if t.metric == "ingredient_f1" else 1)


def render_markdown(run: EvalRun) -> str:
    s, c, h = run.summary, run.config, run.host
    out = [
        f"# Extraction eval: {run.label}",
        "",
        f"- Model: {run.model_params_b:g}B parameters, "
        f"server reports `{run.served_model or 'unknown'}`",
        f"- Started: {run.started_at}",
        f"- Host: {h.get('label') or 'unlabelled'} ({h.get('platform')}, {h.get('machine')}, "
        f"{h.get('cpu_count')} CPUs)",
        f"- Config: tier 2 {'on' if c.get('tier2') else 'off'}, LLM timeout "
        f"{c.get('llm_timeout_s')} s, catalog {c.get('catalog')}, "
        f"git {c.get('git_sha') or 'unknown'}",
        f"- Dataset sha256: `{c.get('dataset_sha256')}`",
        "",
        "## Targets",
        "",
        "| Metric | Value | Target | Status |",
        "|---|---|---|---|",
    ]
    for t in run.targets:
        note = f" ({t.note})" if t.note else ""
        out.append(f"| {t.metric} | {_value(t)} | {t.target} | {t.status}{note} |")
    out += [
        "",
        "## Detail",
        "",
        f"- Links run: {s.n_links} ({s.n_recipe} recipes, {s.n_nonrecipe} non-recipes)",
        f"- Outcomes: {', '.join(f'{k} {v}' for k, v in s.outcome_counts.items()) or 'none'}",
        f"- Model calls: {s.n_calls} ({s.n_schema_errors} schema errors, "
        f"{s.n_calls_excluded} timeouts/unavailable/budget excluded from the JSON rate)",
        f"- Ingredients (loose match, {s.f1_links} links): "
        f"precision {_num(s.ingredient_precision, 3)}, "
        f"recall {_num(s.ingredient_recall, 3)}, F1 {_num(s.ingredient_f1, 3)}, "
        f"strict F1 {_num(s.ingredient_strict_f1, 3)}",
        f"- Tier 1 time (n={s.tier1_n}): p50 {_num(s.tier1_p50_s, 1)} s, "
        f"p90 {_num(s.tier1_p90_s, 1)} s",
        f"- Tier 2 time (n={s.tier2_n}): p50 {_num(s.tier2_p50_s, 1)} s",
        f"- Non-recipe rejection: {_pct(s.nonrecipe_rejection_rate)}; "
        f"non-recipes wrongly usable: {s.false_usable_nonrecipe}",
        f"- Catalog match rate: {_pct(s.catalog_match_rate)}",
        f"- Tokens: {s.tokens_in} in, {s.tokens_out} out",
        "",
        "## Usable rate by platform",
        "",
        "| Platform | Usable |",
        "|---|---|",
    ]
    out += [f"| {p} | {_pct(v)} |" for p, v in s.usable_by_platform.items()]
    out += [
        "",
        "## Links",
        "",
        "| Link | Outcome | Code | Tier | Confidence | Precision | Recall | Seconds |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for lk in run.links:
        p, r, _ = prf(lk.tp, lk.fp, lk.fn) if is_scored(lk) else (None, None, None)
        out.append(
            f"| {lk.id} | {lk.outcome} | {lk.error_code or ''} | {lk.tier or ''} | "
            f"{_num(lk.confidence)} | {_num(p)} | {_num(r)} | {lk.wall_seconds:.1f} |"
        )
    out += ["", "## Caveats", ""]
    skipped = int(c.get("links_in_dataset", s.n_links)) - s.n_links
    if skipped > 0:
        out.append(
            f"- {skipped} dataset links were not run (placeholders, unverified candidates or "
            "filtered with --only)."
        )
    if s.n_links < 30:
        out.append(f"- Only {s.n_links} links ran; the target set is 30, so rates are noisy.")
    if c.get("partial"):
        out.append("- PARTIAL RUN: it was interrupted; only the links listed above finished.")
    if not run.on_vm:
        out.append("- Timings were not measured on the VM (host label is not `vm`).")
    if c.get("tier2") and c.get("tier2_available") is False:
        out.append(
            "- Tier 2 was enabled but unavailable (ffmpeg or faster-whisper missing): "
            "uncaptioned videos could not use audio, so usable rate is understated."
        )
    elif c.get("tier2") and s.tier2_n == 0:
        out.append("- Tier 2 was enabled but no link finished on Tier 2; its path is untested.")
    if any(t.status == "pending" for t in run.targets):
        out.append("- Targets marked pending have no data yet.")
    out.append("- Rows list ids, outcomes and ingredient names only; no captions or transcripts.")
    return "\n".join(out) + "\n"


def label_part(label: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", label).strip("-") or "run"


def stem_for(label: str, started_at: str) -> str:
    return f"{started_at[:10]}-{label_part(label)}"


def file_stem(run: EvalRun) -> str:
    return stem_for(run.label, run.started_at)


def unique_stem(run: EvalRun, out_dir: Path) -> str:
    """The file stem, with -2, -3 ... added so an earlier run's files are never overwritten."""
    base = file_stem(run)
    stem, n = base, 1
    while (out_dir / "results" / f"{stem}.json").exists() or (out_dir / f"{stem}.md").exists():
        n += 1
        stem = f"{base}-{n}"
    return stem


def checkpoint_path(out_dir: Path, run_stem: str) -> Path:
    return out_dir / "results" / f"{run_stem}.partial.jsonl"


def append_checkpoint(path: Path, link: LinkResult) -> None:
    """Append one finished link as a JSON line (so an interrupted run loses nothing)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(asdict(link), ensure_ascii=False) + "\n")


def load_checkpoint(path: Path) -> list[LinkResult]:
    links: list[LinkResult] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            links.append(
                LinkResult(**{**row, "calls": [CallStat(**c) for c in row.get("calls", [])]})
            )
    return links


def write_run(run: EvalRun, out_dir: Path) -> tuple[Path, Path]:
    """Write `<out>/results/<date>-<label>.json` and `<out>/<date>-<label>.md`.

    An existing run with the same date and label is kept: the new files get a -2, -3 suffix.
    """
    stem = unique_stem(run, out_dir)
    json_path = out_dir / "results" / f"{stem}.json"
    md_path = out_dir / f"{stem}.md"
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(to_json(run), encoding="utf-8")
    md_path.write_text(render_markdown(run), encoding="utf-8")
    return json_path, md_path
