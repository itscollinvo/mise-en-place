"""Eval report: JSON round trip, Markdown content and output file names."""

from pathlib import Path

from eval_fakes import link, run
from mise.evals.report import (
    append_checkpoint,
    file_stem,
    from_json,
    load_checkpoint,
    render_markdown,
    to_json,
    write_run,
)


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


def test_write_run_never_overwrites_an_earlier_run(tmp_path: Path) -> None:
    first, _ = write_run(run(), tmp_path)
    second, second_md = write_run(run(), tmp_path)
    assert first.name == "2026-12-05-m3b.json" and second.name == "2026-12-05-m3b-2.json"
    assert second_md.name == "2026-12-05-m3b-2.md" and first.exists()


def test_checkpoint_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "results" / "x.partial.jsonl"
    rows = [link("a"), link("b", "needs_paste")]
    for row in rows:
        append_checkpoint(path, row)
    assert load_checkpoint(path) == rows


def test_tier2_caveats() -> None:
    r = run()
    r.config.update(tier2=True, tier2_available=False)
    assert "enabled but unavailable" in render_markdown(r)
    r.config.update(tier2_available=True)
    assert "no link finished on Tier 2" in render_markdown(r)
