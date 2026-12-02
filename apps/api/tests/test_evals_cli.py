"""Eval CLI: exit codes and file output (no model server, network or database)."""

from pathlib import Path
from typing import Any

import pytest

from eval_fakes import link, run
from mise.evals.dataset import EvalEntry
from mise.evals.extraction import main
from mise.evals.report import from_json, load_checkpoint, render_markdown, write_run
from test_evals_dataset import entry, write


def placeholders(tmp_path: Path) -> Path:
    url = "https://www.tiktok.com/@REPLACE_ME/video/0"
    return write(
        tmp_path,
        entry("tt-01", "placeholder", url=url),
        entry("tt-02", "placeholder", url=url),
    )


def test_validate_placeholder_dataset_is_ok(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["validate", "--dataset", str(placeholders(tmp_path))]) == 0
    out = capsys.readouterr().out
    assert "2 links" in out and "placeholder 2" in out and "runnable now (verified): 0" in out


def test_validate_committed_dataset_exits_0() -> None:
    assert main(["validate"]) == 0


def test_validate_fails_on_a_bad_dataset(tmp_path: Path) -> None:
    path = write(tmp_path, entry("a"), entry("a"))
    assert main(["validate", "--dataset", str(path)]) == 1


def test_run_without_base_url_exits_2(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    args = ["run", "--label", "x", "--params-b", "3", "--out", str(tmp_path)]
    assert main(args) == 2


def test_run_with_only_placeholders_exits_2(tmp_path: Path) -> None:
    out = tmp_path / "out"
    args = ["run", "--label", "x", "--params-b", "3", "--base-url", "http://llm.test"]
    assert main([*args, "--dataset", str(placeholders(tmp_path)), "--out", str(out)]) == 2
    assert not out.exists()


def test_run_catalog_db_without_database_url_exits_2(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr("mise.evals.extraction.get_settings", lambda: _NoDb())
    args = ["run", "--label", "x", "--params-b", "3", "--base-url", "http://llm.test"]
    assert main([*args, "--catalog", "db"]) == 2


class _NoDb:
    DATABASE_URL = None


def test_report_re_renders_and_compare_writes_decision(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    json_path, _ = write_run(run("a", 3), tmp_path)
    assert main(["report", str(json_path)]) == 0
    assert "# Extraction eval: a" in capsys.readouterr().out

    out = tmp_path / "out"
    assert main(["compare", str(json_path), "--out", str(out)]) == 0
    decisions = list(out.glob("*-model-decision.md"))
    assert len(decisions) == 1
    assert "Pick: a" in decisions[0].read_text(encoding="utf-8")


def test_report_on_a_missing_file_exits_1(tmp_path: Path) -> None:
    assert main(["report", str(tmp_path / "nope.json")]) == 1


def test_compare_exit_codes(tmp_path: Path) -> None:
    good, _ = write_run(run("a", 3), tmp_path)
    bad_links = [link(f"l{i}", "needs_paste") for i in range(4)]
    bad, _ = write_run(run("b", 7, bad_links), tmp_path)
    out = tmp_path / "out"
    assert main(["compare", str(good), "--out", str(out)]) == 0
    assert main(["compare", str(bad), "--out", str(out)]) == 3
    # a second decision on the same day gets a suffix instead of overwriting the first
    assert len(list(out.glob("*-model-decision*.md"))) == 2


def verified_dataset(tmp_path: Path) -> Path:
    return write(tmp_path, entry("tt-01"), entry("tt-02"))


def patch_run(monkeypatch: pytest.MonkeyPatch, seen: list[str], *, interrupt: bool) -> None:
    async def fake_run_eval(entries: list[EvalEntry], factory: object, **kw: Any) -> list[Any]:
        for e in entries:
            seen.append(e.id)
            kw["on_result"](link(e.id))
            if interrupt:
                raise KeyboardInterrupt
        return []

    monkeypatch.setattr("mise.evals.extraction.run_eval", fake_run_eval)
    monkeypatch.setattr("mise.evals.extraction.served_model", lambda _url: "m.gguf")
    monkeypatch.setattr("mise.evals.extraction.tier2_preflight", lambda: ["ffmpeg is missing"])


def test_interrupted_run_keeps_checkpoint_and_writes_partial_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    patch_run(monkeypatch, seen, interrupt=True)
    out = tmp_path / "out"
    args = ["run", "--label", "m", "--params-b", "3", "--base-url", "http://llm.test"]
    args += ["--dataset", str(verified_dataset(tmp_path)), "--out", str(out), "--no-warmup"]
    with pytest.raises(KeyboardInterrupt):
        main(args)
    assert seen == ["tt-01"]
    checkpoints = list((out / "results").glob("*.partial.jsonl"))
    assert len(checkpoints) == 1
    assert [lk.id for lk in load_checkpoint(checkpoints[0])] == ["tt-01"]
    partial = from_json(next((out / "results").glob("*-m.json")).read_text(encoding="utf-8"))
    assert partial.config["partial"] is True and partial.config["tier2_available"] is False
    assert "PARTIAL RUN" in render_markdown(partial)

    # --resume skips the finished link, completes, writes the final report, drops the checkpoint
    seen.clear()
    patch_run(monkeypatch, seen, interrupt=False)
    assert main([*args, "--resume"]) == 0
    assert seen == ["tt-02"]
    assert not list((out / "results").glob("*.partial.jsonl"))
    finals = sorted((out / "results").glob("*-m*.json"))
    assert len(finals) == 2  # the partial report is kept; the final one got a -2 suffix
    final = from_json(next(f for f in finals if f.stem.endswith("-2")).read_text(encoding="utf-8"))
    assert [lk.id for lk in final.links] == ["tt-01", "tt-02"]
    assert final.config["partial"] is False
