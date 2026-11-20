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
    # True only for evidence drawn from a retrievable, citable document (the RAG
    # corpus). The respond node surfaces exactly these as user-facing citations;
    # rule ids and model names are evidence too, but not something to cite.
    citable: bool = False


@dataclass
class AgentFinding:
    agent: str
    signal: Signal
    confidence: float
    reasons: list[Reason]
    evidence: list[Evidence]
    latency_ms: int
    error: str | None = None


# An agent whose job simply doesn't apply to this input (e.g. the RAG
# verification agent when nothing in the corpus is relevant to the message)
# returns signal="unknown" with an error starting with this prefix. That is NOT
# a failure: the aggregator's fail-safe floor, the "couldn't fully check"
# message, the eval abstention count and `checks_run` all ignore it. Real
# failures (timeout, API error, malformed output) keep a plain error and keep
# every one of those consequences. See docs/DESIGN_DECISIONS.md decision 15.
NOT_APPLICABLE_PREFIX = "not_applicable:"


def is_not_applicable(finding: AgentFinding) -> bool:
    return finding.signal == "unknown" and bool(finding.error) and (finding.error or "").startswith(NOT_APPLICABLE_PREFIX)


def is_failed(finding: AgentFinding) -> bool:
    """An agent that was expected to produce a signal and didn't."""
    return finding.signal == "unknown" and not is_not_applicable(finding)


class Agent(ABC):
    name: ClassVar[str]
    handles: ClassVar[set[str]]

    @abstractmethod
    async def run(self, state: CaseState) -> AgentFinding: ...
