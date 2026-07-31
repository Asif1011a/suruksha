"""Unit tests for PII redaction in core/guardrails/input_filters.py."""
from __future__ import annotations

from core.guardrails.input_filters import redact


def test_redacts_phone_number() -> None:
    assert "9876543210" not in redact("Call me on 9876543210 urgently")


def test_redacts_upi_vpa() -> None:
    assert "priya.sharma@okhdfcbank" not in redact("Send money to priya.sharma@okhdfcbank now")


def test_redacts_card_number() -> None:
    assert "4111111111111111" not in redact("Card number 4111111111111111 was charged")


def test_redacts_account_number() -> None:
    assert "123456789012" not in redact("Debited from account 123456789012")


def test_does_not_redact_ordinary_text() -> None:
    text = "Your order will arrive tomorrow between 2-6 PM."
    assert redact(text) == text
