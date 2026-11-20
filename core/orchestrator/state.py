"""CaseState TypedDict shared across the orchestrator graph (see docs/suraksha-architecture.md §3)."""
from __future__ import annotations

import operator
from typing import Annotated, Literal, TypedDict


class RawInput(TypedDict):
    kind: Literal["text", "image", "call_description"]
    text: str | None
    image_ref: str | None  # object storage key, never raw bytes in state
    # Not in §3, and deliberately at odds with the image_ref comment above: M5
    # has no object storage layer to upload to and reference by key, so the
    # image is carried through in-memory for the single request's lifetime
    # instead. core/orchestrator/graph.py's normalize node clears these back to
    # None immediately after extraction (or failure) -- per the M1 privacy
    # decision, images are never persisted, only the extracted text is. Once
    # real object storage exists, this pair goes away and image_ref does its
    # intended job.
    image_bytes: bytes | None
    image_mime_type: str | None


class Entities(TypedDict):
    urls: list[str]
    upi_vpas: list[str]
    phone_numbers: list[str]
    amounts: list[float]
    claimed_sender: str | None


class CaseState(TypedDict):
    case_id: str
    trace_id: str
    raw_input: RawInput
    language: str
    # The user's explicit language choice ("en" | "ta" | "hi"), overriding
    # detection: detection will sometimes be wrong and the user knows better.
    # None/absent = auto-detect.
    language_hint: str | None
    extracted_text: str
    entities: Entities
    money_already_lost: bool
    findings: Annotated[list, operator.add]
    verdict: dict | None
    action_plan: dict | None
    # Not in §3 -- the final, i18n-resolved and output-validator-checked payload
    # assembled by the respond node. Added because something has to carry that
    # result out of the graph, and CaseState is what flows through every node.
    response: dict | None
