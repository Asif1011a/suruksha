"""core/guardrails/output_validator.py must catch any phone/url not sourced from
the caller's allowlist -- the guardrail against a hallucinated helpline number.
"""
from __future__ import annotations

from core.guardrails.output_validator import validate

ALLOWED_URLS = {"https://cybercrime.gov.in", "https://sancharsaathi.gov.in/sfc"}
ALLOWED_PHONES = {"1930", "1909"}


def test_accepts_response_with_only_allowlisted_channels() -> None:
    response = {
        "verdict": {"level": "SCAM", "score": 1.0},
        "action_plan": {
            "primary": {"name": "National Cybercrime Helpline", "phone": "1930", "url": "https://cybercrime.gov.in"},
        },
    }
    assert validate(response, ALLOWED_URLS, ALLOWED_PHONES) is True


def test_rejects_injected_phone_number_not_in_allowlist() -> None:
    response = {
        "verdict": {"level": "SCAM", "score": 1.0},
        "action_plan": {
            # Attacker/hallucination-injected number, not in OFFICIAL_CHANNELS.
            "primary": {"name": "Fake Helpline", "phone": "9999999999", "url": "https://cybercrime.gov.in"},
        },
    }
    assert validate(response, ALLOWED_URLS, ALLOWED_PHONES) is False


def test_rejects_injected_url_not_in_allowlist() -> None:
    response = {
        "action_plan": {
            "primary": {"name": "Fake Helpline", "phone": "1930", "url": "https://sbi-verify-kyc.co"},
        },
    }
    assert validate(response, ALLOWED_URLS, ALLOWED_PHONES) is False


def test_catches_injection_nested_deep_in_the_response() -> None:
    response = {
        "action_plan": {
            "secondary": {"name": "Legit", "url": "https://sancharsaathi.gov.in/sfc"},
            "extra": [{"nested": {"phone": "1234"}}],
        }
    }
    assert validate(response, ALLOWED_URLS, ALLOWED_PHONES) is False
