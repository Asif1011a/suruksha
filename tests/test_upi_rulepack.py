"""One positive and one negative case per rule in domains/suraksha/rulepacks/."""
from __future__ import annotations

from core.rules.engine import evaluate, load_rulepacks
from domains.suraksha.agents.rules_agent import RULEPACKS_DIR

RULEPACK = load_rulepacks(RULEPACKS_DIR)


def fired_ids(text: str) -> set[str]:
    return {r.id for r in evaluate(RULEPACK, text)}


def test_r001_pin_to_receive_positive() -> None:
    assert "R001_PIN_TO_RECEIVE" in fired_ids("Enter your UPI PIN to receive the refund of Rs 500")


def test_r001_pin_to_receive_negative() -> None:
    assert "R001_PIN_TO_RECEIVE" not in fired_ids("Your OTP is 4532, do not share it with anyone")


def test_r002_screen_share_positive() -> None:
    assert "R002_SCREEN_SHARE" in fired_ids("Please install AnyDesk so I can help you fix this issue")


def test_r002_screen_share_negative() -> None:
    assert "R002_SCREEN_SHARE" not in fired_ids("Please call our support line for help with your account")


def test_r004_digital_arrest_positive() -> None:
    text = "This is CBI, there is a warrant against you, pay the settlement fine immediately to avoid arrest"
    assert "R004_DIGITAL_ARREST" in fired_ids(text)


def test_r004_digital_arrest_negative() -> None:
    text = "Your package is out for delivery, please be available to receive it"
    assert "R004_DIGITAL_ARREST" not in fired_ids(text)


def test_r007_lookalike_domain_positive() -> None:
    text = "Your SBI KYC has expired, update immediately at http://sbi-verify-kyc.co"
    assert "R007_LOOKALIKE_DOMAIN" in fired_ids(text)


def test_r007_lookalike_domain_negative() -> None:
    text = "Your SBI KYC has expired, update immediately at https://sbi.co.in"
    assert "R007_LOOKALIKE_DOMAIN" not in fired_ids(text)
