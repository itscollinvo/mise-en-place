"""Extraction eval CLI: validate the dataset, run it against a model, report, compare models.

    uv run python -m mise.evals.extraction validate
    uv run python -m mise.evals.extraction run --label qwen2.5-3b-q4km --params-b 3
    uv run python -m mise.evals.extraction report docs/evals/results/<file>.json
    uv run python -m mise.evals.extraction compare docs/evals/results/*.json

See docs/evals/README.md. Progress goes to stderr as link id and outcome only.
"""

import argparse
import asyncio
import os
import platform as platform_info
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
from mise.evals.report import EvalRun, build_run, from_json, render_markdown, write_run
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

REPO_ROOT = Path(__file__).resolve().parents[5]
DEFAULT_OUT = REPO_ROOT / "docs" / "evals"
DEFAULT_DATASET = DEFAULT_OUT / "links.toml"
TARGET_LINKS = 30


def _err(message: str) -> None:
    print(message, file=sys.stderr)


def _git_sha() -> str | None:
    try:
        done = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            cwd=REPO_ROOT,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() or None


def cmd_validate(args: argparse.Namespace) -> int:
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
    try:
        ds = load_dataset(args.dataset)
    except DatasetError as exc:
        _err(f"{args.dataset}: invalid\n{exc}")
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
    factory = _build_deps(base_url, args.llm_timeout, args.tier2, args.catalog)
    started_at = datetime.now(UTC).isoformat(timespec="seconds")
    model = served_model(base_url)
    _err(f"Running {len(entries)} links against {model or 'an unidentified model'}")
    links = asyncio.run(
        run_eval(
            entries,
            factory,
            delay_s=args.delay,
            warmup=not args.no_warmup,
            catalog=args.catalog == "db",
            progress=lambda link_id, outcome: _err(f"  {link_id}: {outcome}"),
        )
    )

    settings = eval_settings(base_url, args.llm_timeout, args.tier2)
    probe = plan_notes.load_probe(settings)
    samples: list[float] = []
    if probe is None:
        _err("Plan-notes probe not wired yet (TODO JYR-32); that target stays pending.")
    else:
        samples = asyncio.run(plan_notes.measure(probe, args.plan_notes_runs))

    run = build_run(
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
            "llm_timeout_s": args.llm_timeout,
            "catalog": args.catalog,
            "dataset_sha256": ds.sha256,
            "git_sha": _git_sha(),
            "links_in_dataset": len(ds.entries),
            "include_candidates": args.include_candidates,
            "delay_s": args.delay,
        },
        links=links,
        plan_notes_seconds=samples,
    )
    json_path, md_path = write_run(run, args.out)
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
    decision = decide(runs)
    text = render_decision(decision)
    path = args.out / f"{datetime.now(UTC).date().isoformat()}-model-decision.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    print(text)
    print(f"Wrote {path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m mise.evals.extraction", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    v = sub.add_parser("validate", help="check the dataset file")
    v.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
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
    r.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    r.add_argument("--out", type=Path, default=DEFAULT_OUT)
    r.set_defaults(func=cmd_run)

    rep = sub.add_parser("report", help="re-render the Markdown for a result file")
    rep.add_argument("result", type=Path)
    rep.add_argument("--out", type=Path, default=None, help="write here instead of stdout")
    rep.set_defaults(func=cmd_report)

    c = sub.add_parser("compare", help="pick a model from several result files")
    c.add_argument("results", type=Path, nargs="+")
    c.add_argument("--out", type=Path, default=DEFAULT_OUT)
    c.set_defaults(func=cmd_compare)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    code: int = args.func(args)
    return code


if __name__ == "__main__":
    sys.exit(main())
