"""Closed set of reason codes an LLM agent may emit (see the M3 pattern-agent request
in the project history). A model may never invent a code -- anything outside this set
is dropped at parse time and logged, never surfaced to a user. Same code/message_key
pairing convention as the rulepack's Reason objects, resolved via i18n at respond time.
"""
from __future__ import annotations

REASON_CODES: dict[str, str] = {
    "P001_URGENCY_PRESSURE": "pattern.urgency_pressure",
    "P002_IMPERSONATES_AUTHORITY": "pattern.impersonates_authority",
    "P003_UNSOLICITED_FINANCIAL_OFFER": "pattern.unsolicited_financial_offer",
    "P004_REQUESTS_SENSITIVE_ACTION": "pattern.requests_sensitive_action",
    "P005_SUSPICIOUS_LINK_OR_CONTACT": "pattern.suspicious_link_or_contact",
    "P006_EMOTIONAL_MANIPULATION": "pattern.emotional_manipulation",
    # Verification agent (M6): claims checked against the retrieved corpus.
    "V010_CONTRADICTS_OFFICIAL_GUIDANCE": "verification.contradicts_guidance",
    "V011_UNSUPPORTED_DEADLINE_OR_PENALTY": "verification.unsupported_deadline",
    "V012_IMPERSONATES_OFFICIAL_BODY": "verification.impersonates_official_body",
}
