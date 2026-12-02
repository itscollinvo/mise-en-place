"""Eval CLI: exit codes and file output (no model server, network or database)."""

from pathlib import Path

import pytest

from eval_fakes import run
from mise.evals.extraction import DEFAULT_DATASET, main
from mise.evals.report import write_run
from test_evals_dataset import entry, write


def test_validate_committed_dataset_is_ok_with_placeholders(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["validate"]) == 0
    out = capsys.readouterr().out
    assert "30 links" in out and "placeholder 30" in out and "runnable now (verified): 0" in out
    assert DEFAULT_DATASET.is_file()


def test_validate_fails_on_a_bad_dataset(tmp_path: Path) -> None:
    path = write(tmp_path, entry("a"), entry("a"))
    assert main(["validate", "--dataset", str(path)]) == 1


def test_run_without_base_url_exits_2(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    args = ["run", "--label", "x", "--params-b", "3", "--out", str(tmp_path)]
    assert main(args) == 2


def test_run_with_only_placeholders_exits_2(tmp_path: Path) -> None:
    args = ["run", "--label", "x", "--params-b", "3", "--base-url", "http://llm.test"]
    assert main([*args, "--out", str(tmp_path)]) == 2
    assert not list(tmp_path.iterdir())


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
