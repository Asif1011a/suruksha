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


# --- citations: a second allowlist, never the channel list (M6) -----------------------

CORPUS_URLS = {"https://www.rbi.org.in/doc1"}


def _with_citation(url: str | None) -> dict:
    return {
        "action_plan": {"primary": {"name": "National Cybercrime Helpline", "phone": "1930", "url": "https://cybercrime.gov.in"}},
        "citations": [{"source": "RBI doc", "url": url}],
    }


def test_a_citation_url_present_in_the_corpus_is_accepted() -> None:
    assert validate(_with_citation("https://www.rbi.org.in/doc1"), ALLOWED_URLS, ALLOWED_PHONES, citation_urls=CORPUS_URLS) is True


def test_a_citation_url_not_in_the_corpus_is_rejected() -> None:
    # e.g. a model- or injection-supplied link that was never ingested.
    assert validate(_with_citation("https://evil.example/x"), ALLOWED_URLS, ALLOWED_PHONES, citation_urls=CORPUS_URLS) is False


def test_citations_fail_closed_when_no_corpus_allowlist_is_supplied() -> None:
    assert validate(_with_citation("https://www.rbi.org.in/doc1"), ALLOWED_URLS, ALLOWED_PHONES) is False


def test_a_citation_with_no_url_needs_no_allowlist() -> None:
    assert validate(_with_citation(None), ALLOWED_URLS, ALLOWED_PHONES) is True


def test_a_corpus_url_cannot_pass_as_a_reporting_channel() -> None:
    response = {"action_plan": {"primary": {"name": "Fake", "phone": "1930", "url": "https://www.rbi.org.in/doc1"}}}
    assert validate(response, ALLOWED_URLS, ALLOWED_PHONES, citation_urls=CORPUS_URLS) is False


def test_a_reporting_channel_url_is_not_a_valid_citation_just_because_it_is_a_channel() -> None:
    # The two lists are independent: only what is actually in the corpus may be cited.
    response = {"citations": [{"source": "x", "url": "https://cybercrime.gov.in"}]}
    assert validate(response, ALLOWED_URLS, ALLOWED_PHONES, citation_urls=CORPUS_URLS) is False


# --- channel names are verbatim, never translated ---------------------------------------

NAMES = {"National Cybercrime Helpline", "Chakshu (Sanchar Saathi)"}


def test_channel_names_pass_when_verbatim() -> None:
    response = {"action_plan": {"primary": {"name": "National Cybercrime Helpline", "phone": "1930"}}}
    assert validate(response, ALLOWED_URLS, ALLOWED_PHONES, allowed_names=NAMES) is True


def test_a_translated_channel_name_is_rejected() -> None:
    response = {"action_plan": {"primary": {"name": "தேசிய சைபர் குற்ற உதவி எண்", "phone": "1930"}}}
    assert validate(response, ALLOWED_URLS, ALLOWED_PHONES, allowed_names=NAMES) is False


def test_names_are_only_checked_when_an_allowlist_is_given() -> None:
    response = {"action_plan": {"primary": {"name": "Anything", "phone": "1930"}}}
    assert validate(response, ALLOWED_URLS, ALLOWED_PHONES) is True
