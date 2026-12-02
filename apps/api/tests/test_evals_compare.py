"""Model decision across eval runs: smallest passing model, ties, pending, none, warnings."""

from eval_fakes import good_links, link, run
from mise.evals.compare import decide, render_decision


def failing(label: str, params: float, **kw: object) -> object:
    links = [link(f"l{i}", "needs_paste") for i in range(4)]
    return run(label, params, links, **kw)  # type: ignore[arg-type]


def test_smallest_model_meeting_all_targets_wins() -> None:
    d = decide([run("7b", 7), run("1.5b", 1.5), run("3b", 3)])
    assert d.pick == "1.5b" and not d.provisional


def test_models_that_miss_a_target_are_skipped() -> None:
    d = decide([failing("1.5b", 1.5), run("3b", 3)])  # type: ignore[list-item]
    assert d.pick == "3b"


def test_tie_on_size_goes_to_the_faster_tier1() -> None:
    slow = [link(f"s{i}", predicted=["a"], labels=["a"], tp=1, seconds=50) for i in range(4)]
    d = decide([run("slow", 3, slow), run("fast", 3, good_links())])
    assert d.pick == "fast"


def test_pending_target_makes_the_pick_provisional() -> None:
    d = decide([run("3b", 3, plan_notes=[])])
    assert d.pick == "3b" and d.provisional
    assert "plan_notes_p50_s" in d.reason
    assert "provisional" in render_decision(d)


def test_no_model_qualifies_names_the_closest() -> None:
    d = decide([failing("1.5b", 1.5), failing("3b", 3)])  # type: ignore[list-item]
    assert d.pick is None and "Closest" in d.reason
    assert "no pick" in render_decision(d)


def test_dataset_hash_and_host_mismatch_warn() -> None:
    d = decide([run("a", 1.5, sha="one"), run("b", 3, sha="two", host_label="laptop")])
    text = " ".join(d.warnings)
    assert "dataset" in text and "hosts" in text
    assert "Warning" in render_decision(d)
    assert decide([run("a", 1.5), run("b", 3)]).warnings == []


def test_run_off_the_vm_makes_the_pick_provisional() -> None:
    d = decide([run("3b", 3, host_label="")])
    assert d.pick == "3b" and d.provisional
    assert "VM" in d.reason and "VM" in render_decision(d)


def test_different_link_counts_and_candidate_flags_warn() -> None:
    fewer = run("a", 1.5, good_links()[:2])
    candidates = run("b", 3)
    candidates.config["include_candidates"] = True
    text = " ".join(decide([fewer, candidates]).warnings)
    assert "numbers of links" in text and "candidate" in text
