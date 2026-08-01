"""Hardcoded reporting channels. Never model-generated, never string-interpolated from user input."""
from __future__ import annotations

OFFICIAL_CHANNELS = {
    "financial_loss": {
        "name": "National Cybercrime Helpline",
        "phone": "1930",
        "url": "https://cybercrime.gov.in",
        "urgency": "immediate",
    },
    "suspected_fraud_comm": {
        "name": "Chakshu (Sanchar Saathi)",
        "url": "https://sancharsaathi.gov.in/sfc",
    },
    "commercial_spam": {
        "name": "TRAI DND",
        "phone": "1909",
        "note_key": "note.dnd_three_day_window",
    },
    "lost_phone": {
        "name": "CEIR",
        "url": "https://ceir.gov.in",
    },
}

EVIDENCE_CHECKLIST = [
    "checklist.call_log_screenshot",
    "checklist.messages",
    "checklist.upi_confirmation",
    "checklist.bank_debit_alert",
    "checklist.do_not_delete_until_ack",
]

# Served instead of the assembled response when core/guardrails/output_validator.py
# rejects it -- e.g. a phone/url appeared that isn't in OFFICIAL_CHANNELS. Written by
# hand, not derived from anything dynamic, so it can't itself fail validation.
STATIC_FALLBACK_RESPONSE = {
    "verdict": {"level": "CAUTION", "score": None},
    "verdict_message": (
        "We couldn't safely complete this check. Treat the message with caution and "
        "use the official channel below if you want to report it."
    ),
    "reasons": [],
    "action_plan": {
        "primary": OFFICIAL_CHANNELS["suspected_fraud_comm"],
        "secondary": None,
        "checklist": [],
    },
    "checks_run": [],
}
