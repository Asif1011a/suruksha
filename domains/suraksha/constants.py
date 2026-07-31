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
