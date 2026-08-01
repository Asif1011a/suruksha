"""Unit tests for core/evals/metrics.py -- pure arithmetic, no graph/LLM involved."""
from __future__ import annotations

from core.evals.metrics import (
    EvalResult,
    compute_category_metrics,
    compute_metrics,
    false_negative_rate,
    p95_latency_ms,
    predicted_label,
)


def _r(case_id: str, category: str, true_label: str, verdict_level: str, latency_ms: int = 10) -> EvalResult:
    return EvalResult(case_id=case_id, category=category, true_label=true_label, verdict_level=verdict_level, latency_ms=latency_ms)


def test_predicted_label_treats_scam_and_caution_as_positive() -> None:
    assert predicted_label("SCAM") == "scam"
    assert predicted_label("CAUTION") == "scam"
    assert predicted_label("SAFE") == "legit"


def test_perfect_classifier_has_precision_recall_f1_of_one() -> None:
    results = [
        _r("e1", "upi_pin", "scam", "SCAM"),
        _r("e2", "upi_pin", "scam", "SCAM"),
        _r("e3", "bank_alert_legit", "legit", "SAFE"),
        _r("e4", "bank_alert_legit", "legit", "SAFE"),
    ]
    m = compute_metrics("overall", results)
    assert (m.tp, m.fp, m.fn, m.tn) == (2, 0, 0, 2)
    assert m.precision == 1.0
    assert m.recall == 1.0
    assert m.f1 == 1.0
    assert m.weighted_cost == 0.0


def test_false_negative_is_weighted_five_times_a_false_positive() -> None:
    # One missed scam (FN) should cost as much as five false alarms (FP).
    one_fn = [_r("e1", "upi_pin", "scam", "SAFE")]
    five_fp = [_r(f"e{i}", "bank_alert_legit", "legit", "SCAM") for i in range(5)]
    assert compute_metrics("fn", one_fn).weighted_cost == compute_metrics("fp", five_fp).weighted_cost


def test_precision_is_none_for_all_scam_category_with_no_hits() -> None:
    # An all-scam category with zero predicted positives has no TP+FP at all --
    # precision is undefined, not a misleading 0.0.
    results = [_r("e1", "upi_pin", "scam", "SAFE"), _r("e2", "upi_pin", "scam", "SAFE")]
    m = compute_metrics("upi_pin", results)
    assert m.precision is None
    assert m.recall == 0.0


def test_compute_category_metrics_splits_by_category() -> None:
    results = [
        _r("e1", "upi_pin", "scam", "SCAM"),
        _r("e2", "upi_pin", "scam", "SAFE"),
        _r("e3", "delivery_legit", "legit", "SAFE"),
    ]
    by_category = compute_category_metrics(results)
    assert set(by_category) == {"upi_pin", "delivery_legit"}
    assert by_category["upi_pin"].n == 2
    assert by_category["delivery_legit"].n == 1


def test_false_negative_rate() -> None:
    results = [
        _r("e1", "upi_pin", "scam", "SCAM"),
        _r("e2", "upi_pin", "scam", "SAFE"),
        _r("e3", "upi_pin", "scam", "SAFE"),
    ]
    assert false_negative_rate(results) == 2 / 3


def test_false_negative_rate_none_when_no_scam_cases() -> None:
    results = [_r("e1", "bank_alert_legit", "legit", "SAFE")]
    assert false_negative_rate(results) is None


def test_p95_latency_uses_nearest_rank() -> None:
    results = [_r(f"e{i}", "cat", "legit", "SAFE", latency_ms=ms) for i, ms in enumerate(range(1, 101))]
    assert p95_latency_ms(results) == 95.0


def test_p95_latency_empty_is_zero() -> None:
    assert p95_latency_ms([]) == 0.0
