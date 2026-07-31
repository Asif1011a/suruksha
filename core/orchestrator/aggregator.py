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

    # 2. Fail-safe: if any agent errored, we cannot say SAFE.
    floor: VerdictLevel = "CAUTION" if any(f.signal == "unknown" for f in findings) else "SAFE"

    # 3. Weighted fusion of the rest.
    score = sum(
        w * signal_value(f.signal) * f.confidence for f in findings if (w := _WEIGHTS.get(f.agent)) is not None
    )

    level: VerdictLevel
    if score >= _SCAM_SCORE_THRESHOLD:
        level = "SCAM"
    elif score >= _CAUTION_SCORE_THRESHOLD:
        level = "CAUTION"
    else:
        level = floor
    return Verdict(level=level, score=score, driver="fusion")
