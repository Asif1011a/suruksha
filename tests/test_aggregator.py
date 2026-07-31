"""Unit tests for the three fusion paths in core/orchestrator/aggregator.py:
critical rule override, the unknown-floors-at-CAUTION fail-safe, and weighted
arithmetic. "pattern"/"verification" findings are synthetic here -- those agents
don't exist until M3/M6, but the aggregator itself is agent-count-agnostic.
"""
from __future__ import annotations

from core.agents.base import AgentFinding
from core.orchestrator.aggregator import aggregate


def _finding(agent: str, signal: str, confidence: float) -> AgentFinding:
    return AgentFinding(
        agent=agent,
        signal=signal,
        confidence=confidence,
        reasons=[],
        evidence=[],
        latency_ms=1,
    )


def test_critical_rule_override_forces_scam() -> None:
    findings = [_finding("rules", "malicious", 1.0)]
    verdict = aggregate(findings)
    assert verdict.level == "SCAM"
    assert verdict.score == 1.0
    assert verdict.driver == "rules"


def test_critical_override_requires_high_confidence() -> None:
    # malicious but below the 0.95 threshold -- must not hit the override path.
    findings = [_finding("rules", "malicious", 0.6)]
    verdict = aggregate(findings)
    assert verdict.driver == "fusion"


def test_unknown_finding_floors_at_caution() -> None:
    findings = [_finding("rules", "unknown", 0.0)]
    verdict = aggregate(findings)
    assert verdict.level == "CAUTION"
    assert verdict.driver == "fusion"


def test_weighted_arithmetic_reaches_caution() -> None:
    findings = [
        _finding("rules", "suspicious", 0.8),
        _finding("pattern", "malicious", 0.9),
        _finding("verification", "suspicious", 0.7),
    ]
    verdict = aggregate(findings)
    expected_score = 0.5 * 0.5 * 0.8 + 0.3 * 1.0 * 0.9 + 0.2 * 0.5 * 0.7
    assert verdict.score == expected_score
    assert verdict.level == "CAUTION"
    assert verdict.driver == "fusion"


def test_weighted_arithmetic_reaches_scam_without_override() -> None:
    # All malicious but rules' confidence is below the override threshold, so
    # this must reach SCAM purely via the weighted score, not the critical path.
    findings = [
        _finding("rules", "malicious", 0.9),
        _finding("pattern", "malicious", 0.9),
        _finding("verification", "malicious", 0.9),
    ]
    verdict = aggregate(findings)
    assert verdict.level == "SCAM"
    assert verdict.driver == "fusion"


def test_all_benign_is_safe() -> None:
    findings = [
        _finding("rules", "benign", 0.2),
        _finding("pattern", "benign", 0.9),
    ]
    verdict = aggregate(findings)
    assert verdict.level == "SAFE"
    assert verdict.driver == "fusion"
