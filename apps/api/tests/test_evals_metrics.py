"""Pure eval metrics: name matching, F1, percentiles, summary denominators and target checks."""

import pytest

from eval_fakes import link
from mise.evals.metrics import (
    check_targets,
    match_names,
    name_keys,
    percentile,
    prf,
    summarize,
)
from mise.evals.models import CallStat


def test_strict_match_ignores_plural_and_case() -> None:
    m = match_names(["Tomatoes", "onion"], ["tomato", "onions"])
    assert (m.tp, m.fp, m.fn, m.strict_tp) == (2, 0, 0, 2)


def test_synonyms_after_pipe() -> None:
    assert name_keys("scallion|green onion") >= {"scallion", "green onion"}
    m = match_names(["green onions"], ["scallion|green onion"])
    assert (m.tp, m.strict_tp) == (1, 1)


def test_loose_containment_matches_but_is_not_strict() -> None:
    m = match_names(["boneless chicken thighs"], ["chicken thigh"])
    assert (m.tp, m.strict_tp, m.fp, m.fn) == (1, 0, 0, 0)


def test_one_to_one_and_duplicate_prediction_is_false_positive() -> None:
    m = match_names(["garlic", "garlic"], ["garlic"])
    assert (m.tp, m.fp, m.fn) == (1, 1, 0)


def test_strict_pass_runs_before_loose_so_it_cannot_be_stolen() -> None:
    # "chicken" loosely fits "chicken stock" but must keep its own exact prediction.
    m = match_names(["chicken stock", "chicken"], ["chicken", "chicken stock"])
    assert (m.tp, m.strict_tp) == (2, 2)


def test_empty_inputs() -> None:
    assert match_names([], []).tp == 0
    m = match_names([], ["salt"])
    assert (m.tp, m.fp, m.fn) == (0, 0, 1)
    m = match_names(["salt"], [])
    assert (m.tp, m.fp, m.fn) == (0, 1, 0)


def test_prf_division_by_zero_is_none() -> None:
    assert prf(0, 0, 0) == (None, None, None)
    assert prf(0, 0, 3) == (None, 0.0, 0.0)
    p, r, f1 = prf(3, 1, 1)
    assert (p, r, f1) == (0.75, 0.75, 0.75)


def test_percentile() -> None:
    assert percentile([], 0.5) is None
    assert percentile([5.0], 0.9) == 5.0
    assert percentile([3.0, 1.0, 2.0], 0.5) == 2.0
    assert percentile([1.0, 2.0, 3.0, 4.0], 0.5) == 2.5
    assert percentile([0.0, 10.0], 0.9) == pytest.approx(9.0)


def test_summarize_denominators() -> None:
    timeout_call = [CallStat("save_recipe", 1.0, "timeout")]
    bad_json = [CallStat("save_recipe", 1.0, "schema_error")]
    links = [
        link("a", "usable", predicted=["x"], labels=["x"], tp=1, seconds=10, tier=1),
        link("b", "needs_review", predicted=["y"], labels=["z"], fp=1, fn=1, seconds=30, tier=1),
        link("c", "usable", seconds=999, tier=2, predicted=["x"], labels=["x"], tp=1),
        link("d", "transient", seconds=5, calls=timeout_call),
        link("e", "needs_paste", seconds=5, calls=bad_json),
        link("n1", "not_a_recipe", recipe=False),
        link("n2", "usable", recipe=False),
    ]
    s = summarize(links)
    assert (s.n_links, s.n_recipe, s.n_nonrecipe) == (7, 5, 2)
    assert s.usable_count == 2 and s.usable_rate == pytest.approx(2 / 5)  # non-recipes excluded
    # 5 ok calls, 1 schema error, the timeout is excluded but counted
    assert s.valid_json_rate == pytest.approx(5 / 6) and s.n_calls_excluded == 1
    # Tier 1 p50 over tier-1 drafts only (a, b, n2), never the tier-2 or failed links
    assert s.tier1_n == 3 and s.tier1_p50_s == pytest.approx(10.0)
    assert s.tier2_n == 1 and s.tier2_p50_s == 999
    assert s.nonrecipe_rejection_rate == 0.5 and s.false_usable_nonrecipe == 1
    # micro F1 over a, b, c: tp 2, fp 1, fn 1
    assert s.f1_links == 3 and s.ingredient_f1 == pytest.approx(4 / 6)


def test_summarize_with_no_data_is_all_none() -> None:
    s = summarize([])
    assert s.valid_json_rate is None and s.usable_rate is None and s.ingredient_f1 is None
    assert s.tier1_p50_s is None and s.catalog_match_rate is None


def test_check_targets_met_missed_pending() -> None:
    good = [link(f"l{i}", predicted=["a"], labels=["a"], tp=1, seconds=20) for i in range(4)]
    by = {t.metric: t for t in check_targets(summarize(good), 5.0)}
    assert {t.status for t in by.values()} == {"met"}

    bad = [link("a", "needs_paste", calls=[CallStat("save_recipe", 1, "schema_error")])]
    by = {t.metric: t for t in check_targets(summarize(bad), 20.0)}
    assert by["valid_json_rate"].status == "missed"
    assert by["usable_rate"].status == "missed"
    assert by["ingredient_f1"].status == "pending"  # no scored links
    assert by["tier1_p50_s"].status == "pending"
    assert by["plan_notes_p50_s"].status == "missed"

    none = {t.metric: t for t in check_targets(summarize(good), None)}
    assert none["plan_notes_p50_s"].status == "pending"
    off_vm = {t.metric: t for t in check_targets(summarize(good), 1.0, on_vm=False)}
    assert "VM" in off_vm["tier1_p50_s"].note


def test_tier1_latency_excludes_links_without_a_model_call() -> None:
    jsonld = link("web-1", platform="web", seconds=1.0, calls=[])
    model = link("tt-01", seconds=40.0)
    s = summarize([jsonld, model])
    assert s.tier1_n == 1 and s.tier1_p50_s == 40.0
