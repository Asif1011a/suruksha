"""Agent contract: AgentFinding is the only thing the aggregator ever sees."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import ClassVar, Literal

from core.orchestrator.state import CaseState

Signal = Literal["benign", "suspicious", "malicious", "unknown"]


@dataclass
class Reason:
    code: str
    message_key: str
    params: dict = field(default_factory=dict)


@dataclass
class Evidence:
    source: str
    url: str | None = None
    excerpt: str | None = None


@dataclass
class AgentFinding:
    agent: str
    signal: Signal
    confidence: float
    reasons: list[Reason]
    evidence: list[Evidence]
    latency_ms: int
    error: str | None = None


class Agent(ABC):
    name: ClassVar[str]
    handles: ClassVar[set[str]]

    @abstractmethod
    async def run(self, state: CaseState) -> AgentFinding: ...
