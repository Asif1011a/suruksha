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

from core.agents.base import AgentFinding, Signal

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

_CRITICAL_CONFIDENCE_THRESHOLD = 0.95
_SCAM_SCORE_THRESHOLD = 0.70
_CAUTION_SCORE_THRESHOLD = 0.35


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
    floor: VerdictLevel = "CAUTION" if any(f.signal == "unknown" for f in findings) else "SAFE"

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
