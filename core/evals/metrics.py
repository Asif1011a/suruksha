"""Precision/recall/F1 per category, FN-weighted cost, and p95 latency (see
docs/suraksha-architecture.md §10). Pure arithmetic over a list of eval
results -- no LLM calls, no I/O.

A case is scored positive ("scam") if the fused verdict level is SCAM or
CAUTION -- both represent "this got flagged," which for a scam case is a hit
and for a legit case is a false alarm. Only SAFE counts as a negative
prediction.

A case is *abstained*, not scored at all, if any agent finding for it was
signal="unknown" -- the system didn't actually check it (agent unavailable,
timed out, rate-limited, malformed response), it just floored to CAUTION per
the "failure biases toward caution" safety property. Scoring an abstention as
a positive prediction is exactly what made a fully rate-limited pattern agent
look like a perfect classifier during a live eval: every case floored to
CAUTION, which happened to match "scam" ground truth by coincidence and
happened to be wrong for every "legit" case. Abstained cases are excluded
from precision/recall/f1/cost and reported separately instead, so a run where
the model couldn't be reached is visibly distinguishable from a run where it
actually classified.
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
    latency_ms: int  # time spent in the model call(s) that produced this result, excluding backoff_ms
    abstained: bool = False  # True iff any agent finding for this case was signal="unknown"
    # Time spent asleep in retry backoff for this case (evals/run_evals.py's
    # --live retry loop only; always 0 for mock/cached/non-retried results).
    # Kept separate from latency_ms so p95 latency measures the model, not
    # how long a rate-limited run sat waiting between attempts.
    backoff_ms: int = 0
    # Why this case abstained, as "agent: error" (joined with "; " if several
    # agents failed). None for answered cases. Recorded so a fully-abstained run
    # can be diagnosed (quota vs. 404 model vs. 503 overload vs. bad key vs.
    # timeout) from the results/cache alone, without re-spending quota.
    error: str | None = None
    # The golden case's language tag ("en", "ta", "hi", "hinglish", "tanglish").
    # Lets results be reported per language as well as per category: an aggregate
    # that hides a 0% Tamil recall is worse than useless.
    lang: str = "en"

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
    abstained: int
    abstain_rate: float | None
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

    Abstained results are excluded from the confusion matrix (and therefore
    from precision/recall/f1/weighted_cost) entirely -- they're neither a hit
    nor a miss, they're "didn't check." `n` still counts every result,
    abstained or not, so the denominator behind `abstain_rate` is the full
    category size.
    """
    scored = [r for r in results if not r.abstained]
    abstained_count = len(results) - len(scored)
    tp, fp, fn, tn = _confusion(scored)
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
        abstained=abstained_count,
        abstain_rate=_safe_div(abstained_count, len(results)),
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


def compute_language_metrics(results: list[EvalResult]) -> dict[str, Metrics]:
    by_lang: dict[str, list[EvalResult]] = {}
    for r in results:
        by_lang.setdefault(r.lang, []).append(r)
    return {lang: compute_metrics(lang, rs) for lang, rs in by_lang.items()}


def language_false_negative_rates(results: list[EvalResult]) -> dict[str, float | None]:
    """Per-language false-negative rate (excluding abstained cases)."""
    by_lang: dict[str, list[EvalResult]] = {}
    for r in results:
        by_lang.setdefault(r.lang, []).append(r)
    return {lang: false_negative_rate(rs) for lang, rs in by_lang.items()}


def false_negative_rate(results: list[EvalResult]) -> float | None:
    scored = [r for r in results if not r.abstained]
    tp, _fp, fn, _tn = _confusion(scored)
    return _safe_div(fn, tp + fn)


def p95_latency_ms(results: list[EvalResult]) -> float:
    if not results:
        return 0.0
    latencies = sorted(r.latency_ms for r in results)
    index = max(0, min(len(latencies) - 1, -(-95 * len(latencies) // 100) - 1))
    return float(latencies[index])
