"""Pydantic request/response models for the API layer (see docs/suraksha-architecture.md §9)."""
from __future__ import annotations

from pydantic import BaseModel


class CheckRequest(BaseModel):
    text: str
    client_id: str | None = None
    store_text: bool = False
    money_already_lost: bool = False


class VerdictOut(BaseModel):
    level: str
    score: float | None


class ReasonOut(BaseModel):
    code: str
    message: str


class ChannelOut(BaseModel):
    name: str
    phone: str | None = None
    url: str | None = None
    urgency: str | None = None
    note_key: str | None = None


class ActionPlanOut(BaseModel):
    primary: ChannelOut | None
    secondary: ChannelOut | None
    checklist: list[str]


class CheckResponse(BaseModel):
    case_id: str
    trace_id: str
    verdict: VerdictOut
    verdict_message: str
    reasons: list[ReasonOut]
    action_plan: ActionPlanOut
    checks_run: list[str]
