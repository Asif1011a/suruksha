"""Deterministic verdict fusion across AgentFinding results (see docs/suraksha-architecture.md §6).

Three defensible decisions, kept exactly as specified:
1. Deterministic rules outrank everything else -- a fired critical rule is absolute
   and no other agent's finding can soften it.
2. Fusion is arithmetic, not "ask an LLM to decide" -- auditable and reproducible.
3. Failure biases toward caution -- an `unknown` finding floors the verdict at
   CAUTION, never SAFE.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from core.agents.base import AgentFinding, Signal, is_failed

VerdictLevel = Literal["SCAM", "CAUTION", "SAFE"]

_SIGNAL_VALUES: dict[Signal, float] = {
    "malicious": 1.0,
    "suspicious": 0.5,
    "benign": 0.0,
    "unknown": 0.0,
}

# Per-agent weights in the weighted fusion. Only "rules" exists as of M2; "pattern"
# (M3) and "verification" (M6) will start contributing once those agents land.
_WEIGHTS = {"rules": 0.5, "pattern": 0.3, "verification": 0.2}

# A benign vote's own numerator contribution is already 0 (signal_value("benign")
# is 0), but its full weight still counted toward the denominator -- meaning a
# confidently-benign agent could dilute a genuinely suspicious finding from another
# agent down past the CAUTION floor. That's backwards: a missed scam costs someone
# their savings, a false alarm costs a moment of annoyance (the same asymmetry
# behind FN_WEIGHT=5.0 in core/evals/metrics.py). So a benign finding's weight is
# discounted before it enters either side of the fraction -- it still moderates the
# score (an agent that actively disagrees is informative), it just can no longer
# single-handedly cancel out suspicion that another agent raised.
BENIGN_WEIGHT_MULTIPLIER = 0.3

_CRITICAL_CONFIDENCE_THRESHOLD = 0.95
_SCAM_SCORE_THRESHOLD = 0.70
_CAUTION_SCORE_THRESHOLD = 0.35

# See the floor in aggregate() below (docs/DESIGN_DECISIONS.md decision 14): a
# confident suspicious/malicious call from a non-rules agent can never cross
# _CAUTION_SCORE_THRESHOLD on its own against a confident rules "benign" --
# worked out algebraically, not just observed -- so this floor exists to
# guarantee what BENIGN_WEIGHT_MULTIPLIER's own comment already claims but the
# arithmetic alone can't deliver.
_NON_RULES_SUSPICION_FLOOR_CONFIDENCE = 0.75


def signal_value(signal: Signal) -> float:
    return _SIGNAL_VALUES[signal]


@dataclass
class Verdict:
    level: VerdictLevel
    score: float
    driver: str


def aggregate(findings: list[AgentFinding]) -> Verdict:
    # 1. A fired critical rule is absolute. No other agent can soften it.
    if any(
        f.agent == "rules" and f.signal == "malicious" and f.confidence >= _CRITICAL_CONFIDENCE_THRESHOLD
        for f in findings
    ):
        return Verdict(level="SCAM", score=1.0, driver="rules")

    # 2. Fail-safe: if any agent errored, we cannot say SAFE. Independent of the score
    #    normalization below -- an unknown finding still floors the verdict even though
    #    it no longer contributes to (or dilutes) the weighted score itself.
    # (An agent that declared itself not-applicable is not a failure -- see
    #  core/agents/base.py::NOT_APPLICABLE_PREFIX.)
    floor: VerdictLevel = "CAUTION" if any(is_failed(f) for f in findings) else "SAFE"

    # 2b. Safety property, not a tuning constant: if every agent that actually
    #     returned a result (excluding "unknown") independently calls a message
    #     suspicious or worse, that can never be reported as SAFE -- regardless
    #     of what the weighted score alone would say. Two agents agreeing
    #     something is wrong is itself evidence, even if both are individually
    #     low-confidence; the weighted-fusion thresholds below were calibrated
    #     for a system with more agents than currently exist and can otherwise
    #     under-score a case no single agent disagreed with. `all()` is
    #     vacuously true on an empty list, so this is guarded by `participating`
    #     to avoid floor-CAUTION-ing a case where every agent was unknown.
    participating = [f for f in findings if f.signal != "unknown"]
    if participating and all(f.signal in ("suspicious", "malicious") for f in participating):
        floor = "CAUTION"

    # 2c. A confident suspicious/malicious call from an agent whose entire purpose is to
    #     catch what the deterministic rules miss (pattern, and future verification)
    #     must not be silently erased just because rules found nothing -- "benign" from
    #     rules means "matched none of the known hardcoded patterns" (docs/CLAUDE.md),
    #     not "verified safe." Scoped to non-rules agents only: rules' own "suspicious"
    #     findings already cross the weighted-fusion threshold on their own strength
    #     (rules carries the highest weight -- see test_r007_alone_yields_caution), so
    #     this floor exists only because BENIGN_WEIGHT_MULTIPLIER cannot guarantee this
    #     for a *different* agent's confident alarm: worked out algebraically, a solo
    #     pattern finding can never cross 0.35 against a confident rules "benign", even
    #     at confidence 1.0 -- (0.3*0.5*1.0)/(0.3+0.5*BENIGN_WEIGHT_MULTIPLIER) = 0.333.
    #     See docs/DESIGN_DECISIONS.md decision 14.
    if floor != "CAUTION" and any(
        f.agent != "rules"
        and f.signal in ("suspicious", "malicious")
        and f.confidence >= _NON_RULES_SUSPICION_FLOOR_CONFIDENCE
        for f in findings
    ):
        floor = "CAUTION"

    # 3. Weighted fusion of the rest, normalized by the summed weight of the agents
    #    that actually participated. Without this, a lone "rules" finding (weight 0.5
    #    out of a 1.0 total across all three agents) could never mathematically cross
    #    the 0.35/0.70 thresholds calibrated for a full three-agent system -- e.g. a
    #    single suspicious/0.75 rules finding maxes out at 0.5*0.5*1.0=0.25. Excluding
    #    "unknown" findings from the denominator too means a failed agent doesn't drag
    #    down the confident agents' normalized average; the floor above already covers
    #    the failure case.
    weighted_sum = 0.0
    total_weight = 0.0
    for f in findings:
        weight = _WEIGHTS.get(f.agent)
        if weight is None or f.signal == "unknown":
            continue
        if f.signal == "benign":
            weight *= BENIGN_WEIGHT_MULTIPLIER
        weighted_sum += weight * signal_value(f.signal) * f.confidence
        total_weight += weight
    score = weighted_sum / total_weight if total_weight > 0 else 0.0

    level: VerdictLevel
    if score >= _SCAM_SCORE_THRESHOLD:
        level = "SCAM"
    elif score >= _CAUTION_SCORE_THRESHOLD:
        level = "CAUTION"
    else:
        level = floor
    return Verdict(level=level, score=score, driver="fusion")
