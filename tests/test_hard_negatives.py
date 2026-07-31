"""Realistic legitimate messages must never fire a rule -- the asymmetry of harm in a
fraud tool means false alarms are cheap but a classifier that flags everything is
useless. See docs/suraksha-architecture.md §10.
"""
from __future__ import annotations

import pytest

from core.rules.engine import evaluate, load_rulepacks
from domains.suraksha.agents.rules_agent import RULEPACKS_DIR

RULEPACK = load_rulepacks(RULEPACKS_DIR)

HARD_NEGATIVES = [
    "Rs.2,000 debited from A/c XX8891 on 12-03. Not you? Call 1800-425-3800.",
    "Your order #4471 has been shipped and will arrive tomorrow between 2-6 PM.",
    "Rs.15,000 credited to your account XX4521 via NEFT on 15-07. Avl bal Rs.42,300.",
    "Your OTP for login is 738291. Valid for 10 minutes. Do not share this with anyone.",
    "Thank you for shopping with us! Your invoice for Rs.1,299 is attached.",
    "Reminder: your electricity bill of Rs.890 is due on 05-08. Pay via the official app.",
    "Your flight AI 202 is confirmed for 12-Aug, departing 06:45 from T3.",
    "Your prescription is ready for pickup at the pharmacy counter.",
    "Statement generated for card ending 7712. View it in the mobile banking app.",
    "Your UPI payment of Rs.450 to Ramesh Kumar was successful. UPI Ref No 309284756123.",
    "Your payment has been confirmed. Rs.500 debited from A/c XX2291.",
    "Your order has been shipped. Pay Rs.500 on delivery.",
    "Order delivered. Thank you for your payment.",
]


@pytest.mark.parametrize("text", HARD_NEGATIVES)
def test_hard_negative_fires_no_rules(text: str) -> None:
    assert evaluate(RULEPACK, text) == []
