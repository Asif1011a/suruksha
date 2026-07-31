"""CaseState TypedDict shared across the orchestrator graph (see docs/suraksha-architecture.md §3)."""
from __future__ import annotations

import operator
from typing import Annotated, Literal, TypedDict


class RawInput(TypedDict):
    kind: Literal["text", "image", "call_description"]
    text: str | None
    image_ref: str | None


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
