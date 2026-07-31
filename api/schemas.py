"""Pydantic request/response models for the API layer (see docs/suraksha-architecture.md §9)."""
from __future__ import annotations

from pydantic import BaseModel, Field


class CheckRequest(BaseModel):
    text: str
    client_id: str | None = None
    store_text: bool = False


class ReasonOut(BaseModel):
    code: str
    message_key: str
    params: dict = Field(default_factory=dict)


class EvidenceOut(BaseModel):
    source: str
    url: str | None = None
    excerpt: str | None = None


class CheckResponse(BaseModel):
    case_id: str
    trace_id: str
    # Raw rules-agent AgentFinding.signal -- not a fused SCAM/CAUTION/SAFE verdict.
    # The aggregator that produces those levels is M2.
    signal: str
    confidence: float
    reasons: list[ReasonOut]
    evidence: list[EvidenceOut]
    error: str | None = None
    note: str
