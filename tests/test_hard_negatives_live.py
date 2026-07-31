"""Live check: run the hard-negative corpus through the *real* pattern agent (not
mocked) and report anything it flags as suspicious/malicious, or any message it
fails to classify at all. Requires MODEL_API_KEY; excluded by default via
pyproject.toml's `addopts = "-m 'not live'"`.

Run it with:

    MODEL_API_KEY=... pytest -m live tests/test_hard_negatives_live.py -v

The corpus is intentionally duplicated from tests/test_hard_negatives.py rather
than imported from it -- a same-named `tests` package already installed
elsewhere on this machine's site-packages shadows the local tests/ directory
for any `import tests.x` done outside of pytest's own rootdir-based collection,
so a plain cross-module import is unreliable here. Keep the two lists in sync
by hand if the corpus changes.
"""
from __future__ import annotations

import os

import pytest
from conftest import make_case_state

from domains.suraksha.agents.pattern_agent import PatternAgent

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


@pytest.mark.live
@pytest.mark.asyncio
async def test_hard_negatives_against_live_pattern_agent() -> None:
    if not os.environ.get("MODEL_API_KEY"):
        pytest.skip("MODEL_API_KEY not set")

    agent = PatternAgent()
    false_fires: list[tuple[str, str, float, list[str]]] = []
    call_errors: list[tuple[str, str]] = []

    for text in HARD_NEGATIVES:
        finding = await agent.run(make_case_state(text))
        if finding.signal == "unknown":
            call_errors.append((text, finding.error or ""))
        elif finding.signal != "benign":
            false_fires.append((text, finding.signal, finding.confidence, [r.code for r in finding.reasons]))

    if call_errors:
        report = "\n".join(f"  - {t!r}\n    error: {e}" for t, e in call_errors)
        pytest.fail(f"pattern agent errored on {len(call_errors)}/{len(HARD_NEGATIVES)} hard negatives:\n{report}")

    if false_fires:
        report = "\n".join(f"  - {t!r}\n    -> {s} (confidence {c:.2f}), codes={codes}" for t, s, c, codes in false_fires)
        pytest.fail(
            f"pattern agent false-fired on {len(false_fires)}/{len(HARD_NEGATIVES)} hard negatives:\n{report}"
        )
