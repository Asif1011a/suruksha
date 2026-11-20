"""Pydantic response models for the API layer (see docs/suraksha-architecture.md §9).
POST /v1/check is multipart (text + an optional image field), so its request
"shape" is the individual Form()/File() parameters on the endpoint itself in
api/main.py, not a request model here -- FastAPI's Pydantic-model-as-Form()
binding doesn't combine cleanly with a separate File() field (verified by
hand: mixing them silently fails to parse the body at all).
"""
from __future__ import annotations

from pydantic import BaseModel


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


class CitationOut(BaseModel):
    source: str
    url: str | None = None


class CheckResponse(BaseModel):
    case_id: str
    trace_id: str
    verdict: VerdictOut
    verdict_message: str
    reasons: list[ReasonOut]
    action_plan: ActionPlanOut
    checks_run: list[str]
    citations: list[CitationOut] = []
    # The language the response was rendered in: the user's override if they
    # gave one, else what detection chose ("mixed" renders in English).
    language: str = "en"
