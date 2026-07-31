"""PII redaction run before anything reaches logging or tracing (see docs/CLAUDE.md
safety-critical rules). Best-effort text scrubbing, not a certified PII/DLP system --
it targets the identifiers explicitly named in that rule (phone numbers, UPI VPAs,
account numbers, card-like digit runs), nothing more.

Patterns are applied in a specific order -- phone, then card, then bare account-number
digit runs -- so that a number already redacted by an earlier, more specific pattern
isn't re-matched (or double-counted) by a later, broader one.
"""
from __future__ import annotations

import re

# Indian mobile numbers: 10 digits starting 6-9, optional +91/91 prefix.
_PHONE_RE = re.compile(r"\b(?:\+?91[-\s]?)?[6-9]\d{9}\b")

# Card-like digit runs: 13-19 digits, optionally grouped in blocks of 4 (the first
# three blocks only -- the trailing block absorbs whatever digits remain, 1-7 of
# them, which covers 13-19 digit cards whether formatted or written as one run).
_CARD_RE = re.compile(r"\b\d{4}[ -]?\d{4}[ -]?\d{4}[ -]?\d{1,7}\b")

# Anything else that's a bare 9-18 digit run is treated as an account number.
_ACCOUNT_RE = re.compile(r"\b\d{9,18}\b")

# UPI VPA: local-part@handle, where the handle (unlike an email domain) has no dot.
_VPA_RE = re.compile(r"\b[\w.\-]+@(?!\S*\.)[a-zA-Z]{2,}\b")


def redact(text: str) -> str:
    text = _PHONE_RE.sub("[REDACTED_PHONE]", text)
    text = _CARD_RE.sub("[REDACTED_CARD]", text)
    text = _ACCOUNT_RE.sub("[REDACTED_ACCOUNT]", text)
    text = _VPA_RE.sub("[REDACTED_VPA]", text)
    return text
