"""Decision-table router from verdict to an OFFICIAL_CHANNELS entry (see
docs/suraksha-architecture.md §7). Not an LLM -- a plain decision table over a
frozen constant. Every phone number and URL below is copied verbatim from
OFFICIAL_CHANNELS; nothing here is model-generated or string-interpolated from
user input.
"""
from __future__ import annotations

from core.orchestrator.state import CaseState
from domains.suraksha.constants import EVIDENCE_CHECKLIST, OFFICIAL_CHANNELS


def _is_marketing(state: CaseState) -> bool:
    # No rule or agent currently classifies commercial spam -- that needs its own
    # signal (a rulepack, or a future agent), not invented here. Always False
    # until one exists, so this branch of route() is presently unreachable.
    return False


def route(state: CaseState) -> dict:
    if state.get("money_already_lost"):
        return {
            "primary": OFFICIAL_CHANNELS["financial_loss"],
            "secondary": OFFICIAL_CHANNELS["suspected_fraud_comm"],
            "checklist": EVIDENCE_CHECKLIST,
        }

    verdict = state.get("verdict") or {}
    if verdict.get("level") in ("SCAM", "CAUTION"):
        return {
            "primary": OFFICIAL_CHANNELS["suspected_fraud_comm"],
            "secondary": None,
            "checklist": EVIDENCE_CHECKLIST,
        }

    if _is_marketing(state):
        return {"primary": OFFICIAL_CHANNELS["commercial_spam"], "secondary": None, "checklist": []}

    return {"primary": None, "secondary": None, "checklist": []}
