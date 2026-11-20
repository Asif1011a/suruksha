"""Unit tests for the three fusion paths in core/orchestrator/aggregator.py:
critical rule override, the unknown-floors-at-CAUTION fail-safe, and weighted
arithmetic. Findings are constructed directly here (not run through real agents)
so the aggregator's own arithmetic is what's under test -- "verification" doesn't
exist until M6, but the aggregator itself is agent-count-agnostic.
"""
from __future__ import annotations

from core.agents.base import AgentFinding, Signal
from core.orchestrator.aggregator import aggregate


def _finding(agent: str, signal: Signal, confidence: float) -> AgentFinding:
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


def test_r007_alone_yields_caution() -> None:
    # Before normalization, a lone "rules" finding (weight 0.5 of a 1.0 total across
    # all three agents) could never cross the 0.35 CAUTION threshold on its own --
    # R007's real signal/confidence (suspicious/0.75) maxed out at 0.5*0.5*0.75=0.1875.
    # Normalized by the single participating agent's own weight, it's 0.375: over the
    # threshold, as a fired suspicious rule should be.
    findings = [_finding("rules", "suspicious", 0.75)]
    verdict = aggregate(findings)
    assert verdict.score == 0.375
    assert verdict.level == "CAUTION"
    assert verdict.driver == "fusion"


def test_three_agent_weighted_score_unchanged_by_normalization() -> None:
    # When all three agents participate, their weights already sum to 1.0, so
    # normalizing by total_weight is a no-op -- this pins that the fix doesn't
    # change scoring once/if pattern and verification exist alongside rules.
    findings = [
        _finding("rules", "suspicious", 0.8),
        _finding("pattern", "malicious", 0.9),
        _finding("verification", "suspicious", 0.7),
    ]
    verdict = aggregate(findings)
    pre_normalization_score = 0.5 * 0.5 * 0.8 + 0.3 * 1.0 * 0.9 + 0.2 * 0.5 * 0.7
    assert verdict.score == pre_normalization_score
    assert verdict.level == "CAUTION"


def test_benign_finding_cannot_cancel_a_suspicious_one() -> None:
    # Before BENIGN_WEIGHT_MULTIPLIER, pattern's full weight (0.3) counted toward
    # the denominator even though it contributed nothing to the numerator, diluting
    # rules' suspicious finding below CAUTION. With the discount: numerator stays
    # 0.5*0.5*0.9=0.225, but the denominator is now 0.5 + (0.3*0.3)=0.59 instead of
    # 0.8 -- score 0.381, over the 0.35 threshold.
    findings = [_finding("rules", "suspicious", 0.9), _finding("pattern", "benign", 0.1)]
    verdict = aggregate(findings)
    assert verdict.level == "CAUTION"
    assert verdict.driver == "fusion"


def test_all_benign_still_yields_safe_with_multiplier() -> None:
    # The multiplier changes how much benign findings dilute *other* agents'
    # signal; it doesn't manufacture suspicion out of nothing when every agent
    # agrees the message is benign. Numerator is 0 regardless of the discounted
    # denominator, so this must still land on SAFE.
    findings = [_finding("rules", "benign", 0.2), _finding("pattern", "benign", 0.9)]
    verdict = aggregate(findings)
    assert verdict.level == "SAFE"
    assert verdict.driver == "fusion"


def test_critical_override_still_wins_over_a_benign_finding() -> None:
    # The critical-rule-override path runs before the weighted-fusion section
    # entirely, so BENIGN_WEIGHT_MULTIPLIER must have zero effect on it even when
    # another agent's benign finding is present alongside the critical one.
    findings = [_finding("rules", "malicious", 1.0), _finding("pattern", "benign", 0.1)]
    verdict = aggregate(findings)
    assert verdict.level == "SCAM"
    assert verdict.score == 1.0
    assert verdict.driver == "rules"


def test_unanimous_suspicion_floors_at_caution_even_below_threshold() -> None:
    # Two agents, both low-confidence suspicious, no one benign or unknown.
    # Weighted score alone: (0.3*0.5*0.05 + 0.2*0.5*0.05) / (0.3+0.2) = 0.025 --
    # nowhere near the 0.35 CAUTION threshold. But every agent that returned a
    # result called it suspicious, and that agreement is itself a safety-relevant
    # signal the score alone doesn't capture -- this must not be SAFE.
    findings = [_finding("pattern", "suspicious", 0.05), _finding("verification", "suspicious", 0.05)]
    verdict = aggregate(findings)
    assert verdict.score == 0.025
    assert verdict.level == "CAUTION"
    assert verdict.driver == "fusion"


def test_mixed_suspicious_and_benign_still_follows_normal_fusion() -> None:
    # One agent disagrees (benign), so this is NOT unanimous suspicion -- the
    # floor must not fire, and a low weighted score should still land on SAFE,
    # same as before this change.
    findings = [_finding("rules", "suspicious", 0.1), _finding("pattern", "benign", 0.9)]
    verdict = aggregate(findings)
    assert verdict.level == "SAFE"
    assert verdict.driver == "fusion"


def test_all_benign_unaffected_by_unanimous_suspicion_floor() -> None:
    # Every agent agreeing "benign" is the opposite of unanimous suspicion --
    # the new floor must never manufacture CAUTION out of universal agreement
    # that a message is fine.
    findings = [_finding("rules", "benign", 0.9), _finding("pattern", "benign", 0.9)]
    verdict = aggregate(findings)
    assert verdict.level == "SAFE"
    assert verdict.driver == "fusion"


def test_critical_override_unaffected_by_unanimous_suspicion_floor() -> None:
    # A critical rule fire must still short-circuit straight to SCAM before the
    # unanimous-suspicion floor (or any other floor logic) is even evaluated,
    # even when a second agent's own finding would separately satisfy it.
    findings = [_finding("rules", "malicious", 1.0), _finding("pattern", "suspicious", 0.9)]
    verdict = aggregate(findings)
    assert verdict.level == "SCAM"
    assert verdict.score == 1.0
    assert verdict.driver == "rules"


def test_solo_confident_pattern_suspicion_floors_at_caution() -> None:
    # A confident rules "benign" (weight 0.5, discounted to 0.15) mathematically
    # outweighs a solo pattern "suspicious" finding (weight 0.3) no matter how
    # confident pattern is -- even at confidence 1.0 the weighted score alone
    # tops out at 0.333, under the 0.35 CAUTION threshold. Without this floor,
    # the pattern agent's entire purpose -- catching what the fixed rules miss --
    # could be silently cancelled by rules finding nothing.
    findings = [_finding("rules", "benign", 1.0), _finding("pattern", "suspicious", 0.85)]
    verdict = aggregate(findings)
    assert verdict.level == "CAUTION"
    assert verdict.driver == "fusion"


def test_solo_pattern_suspicion_below_floor_confidence_stays_safe() -> None:
    # Just under the 0.75 floor confidence -- the floor must not fire, and the
    # weighted math alone (score 0.233) stays well under 0.35, so this is a
    # genuine SAFE, not an accidental near-miss of some other path.
    findings = [_finding("rules", "benign", 1.0), _finding("pattern", "suspicious", 0.7)]
    verdict = aggregate(findings)
    assert verdict.level == "SAFE"
    assert verdict.driver == "fusion"


def test_solo_confident_verification_suspicion_floors_at_caution() -> None:
    # Same shape as the pattern case, for the not-yet-built "verification" (M6)
    # agent -- the floor is scoped to "any non-rules agent", not just pattern.
    findings = [_finding("rules", "benign", 1.0), _finding("verification", "malicious", 0.8)]
    verdict = aggregate(findings)
    assert verdict.level == "CAUTION"
    assert verdict.driver == "fusion"


# --- not-applicable is not a failure (M6; DESIGN_DECISIONS decision 15) ------------

NA = "not_applicable:no_grounding"


def _na(agent: str = "verification") -> AgentFinding:
    return AgentFinding(agent=agent, signal="unknown", confidence=0.0, reasons=[], evidence=[], latency_ms=1, error=NA)


def test_a_not_applicable_agent_does_not_floor_a_clean_message_at_caution() -> None:
    # The RAG agent finding nothing relevant in the corpus must not turn every
    # ordinary message into CAUTION.
    findings = [_finding("rules", "benign", 1.0), _finding("pattern", "benign", 0.9), _na()]
    verdict = aggregate(findings)
    assert verdict.level == "SAFE"


def test_a_genuinely_failed_agent_still_floors_at_caution() -> None:
    failed = AgentFinding("verification", "unknown", 0.0, [], [], 1, "TimeoutError: ")
    findings = [_finding("rules", "benign", 1.0), _finding("pattern", "benign", 0.9), failed]
    assert aggregate(findings).level == "CAUTION"


def test_not_applicable_does_not_dilute_or_participate_in_the_score() -> None:
    with_na = aggregate([_finding("rules", "suspicious", 0.75), _na()])
    without = aggregate([_finding("rules", "suspicious", 0.75)])
    assert with_na.score == without.score == 0.375
    assert with_na.level == "CAUTION"


def test_a_not_applicable_agent_does_not_break_unanimous_suspicion() -> None:
    # rules + pattern both suspicious, verification not applicable => still unanimous.
    findings = [_finding("rules", "suspicious", 0.05), _finding("pattern", "suspicious", 0.05), _na()]
    assert aggregate(findings).level == "CAUTION"
