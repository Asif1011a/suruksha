"""Shared test helpers. Import as `from conftest import make_case_state` (not
`tests.conftest`) -- an unrelated same-named `tests` package already installed
elsewhere on this machine's site-packages shadows the local tests/ directory for
any `tests.x` import done outside pytest's own rootdir-based collection.
"""
from __future__ import annotations

from core.orchestrator.state import CaseState


def make_case_state(text: str, *, money_already_lost: bool = False, verdict: dict | None = None) -> CaseState:
    """A fully-populated CaseState for tests that call an agent's run() directly,
    bypassing the graph's ingest/normalize nodes that would otherwise fill this in.
    """
    return {
        "case_id": "test-case",
        "trace_id": "test-trace",
        "raw_input": {"kind": "text", "text": text, "image_ref": None, "image_bytes": None, "image_mime_type": None},
        "language": "en",
        "extracted_text": text,
        "entities": {"urls": [], "upi_vpas": [], "phone_numbers": [], "amounts": [], "claimed_sender": None},
        "money_already_lost": money_already_lost,
        "findings": [],
        "verdict": verdict,
        "action_plan": None,
        "response": None,
    }
