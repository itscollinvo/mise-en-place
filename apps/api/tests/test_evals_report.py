"""Eval report: JSON round trip, Markdown content and output file names."""

from pathlib import Path

from eval_fakes import link, run
from mise.evals.report import file_stem, from_json, render_markdown, to_json, write_run


def test_json_round_trip_is_equal() -> None:
    original = run(links=[*run().links, link("n1", "not_a_recipe", recipe=False)])
    assert from_json(to_json(original)) == original


def test_markdown_has_targets_table_and_pending() -> None:
    md = render_markdown(run(plan_notes=[]))
    assert "| Metric | Value | Target | Status |" in md
    assert "| usable_rate | 100.0% | >= 75% | met |" in md
    assert "| plan_notes_p50_s | n/a | <= 15 s | pending" in md
    assert "Only 4 links ran" in md
    assert "Timings were not measured" not in md
    assert "Timings were not measured" in render_markdown(run(host_label=""))


def test_report_holds_no_caption_or_transcript_fields() -> None:
    text = to_json(run())
    for key in ("raw_text", "caption", "transcript", "title", "steps"):
        assert f'"{key}"' not in text


def test_write_run_names_and_places_files(tmp_path: Path) -> None:
    r = run(label="qwen2.5 3b/q4")
    assert file_stem(r) == "2026-12-05-qwen2.5-3b-q4"
    json_path, md_path = write_run(r, tmp_path)
    assert json_path == tmp_path / "results" / "2026-12-05-qwen2.5-3b-q4.json"
    assert md_path == tmp_path / "2026-12-05-qwen2.5-3b-q4.md"
    assert from_json(json_path.read_text(encoding="utf-8")) == r
