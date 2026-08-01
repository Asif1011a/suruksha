"""Precision/recall/F1 per category, FN-weighted cost, and p95 latency (see
docs/suraksha-architecture.md §10). Pure arithmetic over a list of eval
results -- no LLM calls, no I/O.

A case is scored positive ("scam") if the fused verdict level is SCAM or
CAUTION -- both represent "this got flagged," which for a scam case is a hit
and for a legit case is a false alarm. Only SAFE counts as a negative
prediction.
"""
from __future__ import annotations

from dataclasses import dataclass

# A missed scam costs money; a false alarm costs annoyance -- see
# docs/suraksha-architecture.md §10.
FN_WEIGHT = 5.0

_POSITIVE_LEVELS = {"SCAM", "CAUTION"}


def predicted_label(verdict_level: str) -> str:
    return "scam" if verdict_level in _POSITIVE_LEVELS else "legit"


@dataclass
class EvalResult:
    case_id: str
    category: str
    true_label: str  # "scam" | "legit"
    verdict_level: str  # "SCAM" | "CAUTION" | "SAFE"
    latency_ms: int

    @property
    def predicted(self) -> str:
        return predicted_label(self.verdict_level)


@dataclass
class Metrics:
    label: str
    n: int
    tp: int
    fp: int
    fn: int
    tn: int
    precision: float | None
    recall: float | None
    f1: float | None
    weighted_cost: float


def _safe_div(numerator: float, denominator: float) -> float | None:
    return numerator / denominator if denominator else None


def _confusion(results: list[EvalResult]) -> tuple[int, int, int, int]:
    tp = sum(1 for r in results if r.true_label == "scam" and r.predicted == "scam")
    fp = sum(1 for r in results if r.true_label == "legit" and r.predicted == "scam")
    fn = sum(1 for r in results if r.true_label == "scam" and r.predicted == "legit")
    tn = sum(1 for r in results if r.true_label == "legit" and r.predicted == "legit")
    return tp, fp, fn, tn


def compute_metrics(label: str, results: list[EvalResult]) -> Metrics:
    """Precision/recall are None (not 0.0) when their denominator is zero -- e.g.
    precision is undefined for an all-scam category with zero predicted positives.
    Rendering that as "n/a" beats silently reporting a misleading 0.0 or 1.0.
    """
    tp, fp, fn, tn = _confusion(results)
    precision = _safe_div(tp, tp + fp)
    recall = _safe_div(tp, tp + fn)
    f1 = None
    if precision is not None and recall is not None and (precision + recall) > 0:
        f1 = 2 * precision * recall / (precision + recall)
    return Metrics(
        label=label,
        n=len(results),
        tp=tp,
        fp=fp,
        fn=fn,
        tn=tn,
        precision=precision,
        recall=recall,
        f1=f1,
        weighted_cost=FN_WEIGHT * fn + fp,
    )


def compute_category_metrics(results: list[EvalResult]) -> dict[str, Metrics]:
    by_category: dict[str, list[EvalResult]] = {}
    for r in results:
        by_category.setdefault(r.category, []).append(r)
    return {category: compute_metrics(category, rs) for category, rs in by_category.items()}


def false_negative_rate(results: list[EvalResult]) -> float | None:
    tp, _fp, fn, _tn = _confusion(results)
    return _safe_div(fn, tp + fn)


def p95_latency_ms(results: list[EvalResult]) -> float:
    if not results:
        return 0.0
    latencies = sorted(r.latency_ms for r in results)
    index = max(0, min(len(latencies) - 1, -(-95 * len(latencies) // 100) - 1))
    return float(latencies[index])
