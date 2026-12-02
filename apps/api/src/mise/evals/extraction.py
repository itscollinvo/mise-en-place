"""Extraction eval CLI: validate the dataset, run it against a model, report, compare models.

    uv run python -m mise.evals.extraction validate
    uv run python -m mise.evals.extraction run --label qwen2.5-3b-q4km --params-b 3
    uv run python -m mise.evals.extraction report docs/evals/results/<file>.json
    uv run python -m mise.evals.extraction compare docs/evals/results/*.json

See docs/evals/README.md. Progress goes to stderr as link id and outcome only.
"""

import argparse
import asyncio
import importlib.util
import os
import platform as platform_info
import shutil
import subprocess
import sys
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

from mise.config import get_settings
from mise.evals import plan_notes
from mise.evals.compare import decide, render_decision
from mise.evals.dataset import DatasetError, load_dataset, runnable
from mise.evals.models import LinkResult
from mise.evals.report import (
    EvalRun,
    append_checkpoint,
    build_run,
    checkpoint_path,
    from_json,
    label_part,
    load_checkpoint,
    render_markdown,
    stem_for,
    write_run,
)
from mise.evals.runner import (
    DepsFactory,
    EvalLLMClient,
    NoCacheImportRepo,
    NullMatcher,
    eval_settings,
    run_eval,
    served_model,
)
from mise.extraction.handler import tier2_transcriber
from mise.extraction.service import ExtractionDeps
from mise.extraction.transcript import fetch_transcript
from mise.extraction.ytdlp import fetch_metadata
from mise.log import configure_logging
from mise.recipes.canonicalize import IngredientMatcher

TARGET_LINKS = 30


def find_evals_dir() -> Path | None:
    """Walk up from this file, then the current directory, looking for docs/evals.

    Returns None in a layout without the repo's docs (for example the Docker image), where the
    caller must pass --dataset and --out.
    """
    for start in (Path(__file__).resolve(), Path.cwd().resolve()):
        for parent in start.parents:
            candidate = parent / "docs" / "evals"
            if candidate.is_dir():
                return candidate
    return None


def resolve_dataset(arg: Path | None) -> Path | None:
    if arg is not None:
        return arg
    base = find_evals_dir()
    return base / "links.toml" if base else None


def resolve_out(arg: Path | None) -> Path | None:
    return arg if arg is not None else find_evals_dir()


def tier2_preflight() -> list[str]:
    """What Tier 2 needs but this host lacks (empty when it can run)."""
    missing = []
    if shutil.which("ffmpeg") is None:
        missing.append("ffmpeg is not on the PATH")
    try:
        found = importlib.util.find_spec("faster_whisper") is not None
    except (ImportError, ValueError):
        found = False
    if not found:
        missing.append("faster-whisper is not installed (uv sync --extra whisper)")
    return missing


def _err(message: str) -> None:
    print(message, file=sys.stderr)


def _git_sha() -> str | None:
    try:
        done = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            cwd=Path(__file__).resolve().parent,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() or None


def cmd_validate(args: argparse.Namespace) -> int:
    dataset = resolve_dataset(args.dataset)
    if dataset is None:
        _err("Cannot find docs/evals: pass --dataset.")
        return 2
    args.dataset = dataset
    try:
        ds = load_dataset(args.dataset)
    except DatasetError as exc:
        _err(f"{args.dataset}: invalid\n{exc}")
        return 1
    by_status = Counter(e.status for e in ds.entries)
    by_platform = Counter(e.platform for e in ds.entries)
    print(f"{args.dataset}: valid, {len(ds.entries)} links (sha256 {ds.sha256[:12]})")
    print("  status:   " + ", ".join(f"{k} {v}" for k, v in sorted(by_status.items())))
    print("  platform: " + ", ".join(f"{k} {v}" for k, v in sorted(by_platform.items())))
    print(
        f"  recipes {sum(e.is_recipe for e in ds.entries)}, "
        f"non-recipes {sum(not e.is_recipe for e in ds.entries)}"
    )
    ready = len(runnable(ds))
    print(f"  runnable now (verified): {ready}")
    if ready < TARGET_LINKS:
        print(f"  note: {TARGET_LINKS - ready} more verified links are needed for a full run")
    return 0


def _build_deps(settings_base_url: str, timeout: float, tier2: bool, catalog: str) -> DepsFactory:
    settings = eval_settings(settings_base_url, timeout, tier2)

    @asynccontextmanager
    async def factory() -> AsyncIterator[tuple[ExtractionDeps, EvalLLMClient]]:
        llm = EvalLLMClient(settings)

        async def with_matcher(matcher: IngredientMatcher) -> ExtractionDeps:
            return ExtractionDeps(
                repo=NoCacheImportRepo(),
                matcher=matcher,
                llm=llm,
                fetch_metadata=fetch_metadata,
                fetch_transcript=fetch_transcript,
                transcribe_audio=tier2_transcriber(settings),
            )

        if catalog == "db":
            from mise.db.engine import get_sessionmaker
            from mise.db.ingredients import SqlIngredientMatcher

            async with get_sessionmaker()() as session:  # read-only: never committed
                yield await with_matcher(SqlIngredientMatcher(session)), llm
        else:
            yield await with_matcher(NullMatcher()), llm

    return factory


def cmd_run(args: argparse.Namespace) -> int:
    base_url = args.base_url or os.environ.get("LLM_BASE_URL")
    if not base_url:
        _err("No model server: pass --base-url or set LLM_BASE_URL (a llama-server address).")
        return 2
    if args.catalog == "db" and not get_settings().DATABASE_URL:
        _err("--catalog db needs DATABASE_URL (read-only ingredient catalog). Use --catalog none.")
        return 2
    dataset, out_dir = resolve_dataset(args.dataset), resolve_out(args.out)
    if dataset is None or out_dir is None:
        _err("Cannot find docs/evals: pass --dataset and --out.")
        return 2
    try:
        ds = load_dataset(dataset)
    except DatasetError as exc:
        _err(f"{dataset}: invalid\n{exc}")
        return 1
    only = {s for s in args.only.split(",") if s} if args.only else None
    entries = runnable(ds, include_candidates=args.include_candidates, only=only)
    if not entries:
        _err(
            "No runnable links. Placeholders never run; fill in links and set status to "
            "'verified' (or 'candidate' with --include-candidates). See docs/evals/README.md."
        )
        return 2

    configure_logging()
    tier2_missing = tier2_preflight() if args.tier2 else []
    for problem in tier2_missing:
        _err(f"WARNING: Tier 2 is on but {problem}; audio transcription will not work.")
    factory = _build_deps(base_url, args.llm_timeout, args.tier2, args.catalog)
    started_at = datetime.now(UTC).isoformat(timespec="seconds")
    model = served_model(base_url)

    # Checkpoint: every finished link is appended to a JSONL file, so an interrupted run keeps
    # its work. --resume reuses the newest checkpoint for this label and skips finished ids.
    order = {e.id: i for i, e in enumerate(entries)}
    base_stem = stem_for(args.label, started_at)
    prior: list[LinkResult] = []
    checkpoint = checkpoint_path(out_dir, base_stem)
    existing = sorted((out_dir / "results").glob(f"*-{label_part(args.label)}.partial.jsonl"))
    if args.resume and existing:
        checkpoint = existing[-1]
        prior = load_checkpoint(checkpoint)
        done = {lk.id for lk in prior}
        entries = [e for e in entries if e.id not in done]
        _err(f"Resuming from {checkpoint.name}: {len(done)} links already done")
    else:
        n = 1
        while checkpoint.exists():
            n += 1
            checkpoint = checkpoint_path(out_dir, f"{base_stem}-{n}")

    finished: list[LinkResult] = list(prior)

    def record(row: LinkResult) -> None:
        finished.append(row)
        append_checkpoint(checkpoint, row)

    def make_run(links: list[LinkResult], samples: list[float], partial: bool) -> EvalRun:
        return build_run(
            label=args.label,
            model_params_b=args.params_b,
            served_model=model,
            started_at=started_at,
            host={
                "label": args.host_label,
                "platform": platform_info.platform(),
                "machine": platform_info.machine(),
                "cpu_count": os.cpu_count(),
            },
            config={
                "tier2": args.tier2,
                "tier2_available": (not tier2_missing) if args.tier2 else None,
                "llm_timeout_s": args.llm_timeout,
                "catalog": args.catalog,
                "dataset_sha256": ds.sha256,
                "git_sha": _git_sha(),
                "links_in_dataset": len(ds.entries),
                "include_candidates": args.include_candidates,
                "delay_s": args.delay,
                "partial": partial,
            },
            links=links,
            plan_notes_seconds=samples,
        )

    _err(f"Running {len(entries)} links against {model or 'an unidentified model'}")
    try:
        asyncio.run(
            run_eval(
                entries,
                factory,
                delay_s=args.delay,
                warmup=not args.no_warmup,
                catalog=args.catalog == "db",
                progress=lambda link_id, outcome: _err(f"  {link_id}: {outcome}"),
                on_result=record,
            )
        )
    except BaseException:
        if finished:
            json_path, md_path = write_run(make_run(list(finished), [], True), out_dir)
            _err(f"Interrupted: wrote a partial report to {json_path} and {md_path}")
            _err(f"Checkpoint kept at {checkpoint}; rerun with --resume to continue.")
        raise

    settings = eval_settings(base_url, args.llm_timeout, args.tier2)
    probe = plan_notes.load_probe(settings)
    samples: list[float] = []
    if probe is None:
        _err("Plan-notes probe not wired yet (TODO JYR-32); that target stays pending.")
    else:
        samples = asyncio.run(plan_notes.measure(probe, args.plan_notes_runs))

    links = sorted(finished, key=lambda lk: order.get(lk.id, len(order)))
    json_path, md_path = write_run(make_run(links, samples, False), out_dir)
    checkpoint.unlink(missing_ok=True)
    print(f"Wrote {json_path}\nWrote {md_path}")
    return 0


def _load_run(path: Path) -> EvalRun:
    return from_json(path.read_text(encoding="utf-8"))


def cmd_report(args: argparse.Namespace) -> int:
    try:
        run = _load_run(args.result)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        _err(f"{args.result}: cannot read result ({type(exc).__name__})")
        return 1
    text = render_markdown(run)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
        print(f"Wrote {args.out}")
    else:
        print(text)
    return 0


def cmd_compare(args: argparse.Namespace) -> int:
    try:
        runs = [_load_run(p) for p in args.results]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        _err(f"cannot read results ({type(exc).__name__})")
        return 1
    out_dir = resolve_out(args.out)
    if out_dir is None:
        _err("Cannot find docs/evals: pass --out.")
        return 2
    decision = decide(runs)
    text = render_decision(decision)
    base = f"{datetime.now(UTC).date().isoformat()}-model-decision"
    path, n = out_dir / f"{base}.md", 1
    while path.exists():  # never overwrite an earlier decision
        n += 1
        path = out_dir / f"{base}-{n}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    print(text)
    print(f"Wrote {path}")
    # 0: a model was picked (possibly provisional). 3: no model meets the targets.
    return 0 if decision.pick is not None else 3


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m mise.evals.extraction", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    v = sub.add_parser("validate", help="check the dataset file")
    v.add_argument("--dataset", type=Path, default=None, help="default: docs/evals/links.toml")
    v.set_defaults(func=cmd_validate)

    r = sub.add_parser("run", help="run the verified links against a model server")
    r.add_argument("--label", required=True, help="run name, e.g. qwen2.5-3b-q4km")
    r.add_argument("--params-b", type=float, required=True, help="model size in billions")
    r.add_argument("--base-url", default=None, help="llama-server URL (default $LLM_BASE_URL)")
    r.add_argument("--llm-timeout", type=float, default=180.0)
    r.add_argument("--tier2", action=argparse.BooleanOptionalAction, default=True)
    r.add_argument("--catalog", choices=["none", "db"], default="none")
    r.add_argument("--include-candidates", action="store_true")
    r.add_argument("--only", default=None, help="comma-separated link ids")
    r.add_argument("--delay", type=float, default=3.0, help="seconds between links")
    r.add_argument("--no-warmup", action="store_true")
    r.add_argument("--plan-notes-runs", type=int, default=10)
    r.add_argument("--host-label", default="", help='use "vm" on the target machine')
    r.add_argument("--resume", action="store_true", help="skip links in the label's checkpoint")
    r.add_argument("--dataset", type=Path, default=None, help="default: docs/evals/links.toml")
    r.add_argument("--out", type=Path, default=None, help="default: docs/evals")
    r.set_defaults(func=cmd_run)

    rep = sub.add_parser("report", help="re-render the Markdown for a result file")
    rep.add_argument("result", type=Path)
    rep.add_argument("--out", type=Path, default=None, help="write here instead of stdout")
    rep.set_defaults(func=cmd_report)

    c = sub.add_parser("compare", help="pick a model from several result files")
    c.add_argument("results", type=Path, nargs="+")
    c.add_argument("--out", type=Path, default=None, help="default: docs/evals")
    c.set_defaults(func=cmd_compare)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    code: int = args.func(args)
    return code


if __name__ == "__main__":
    sys.exit(main())
