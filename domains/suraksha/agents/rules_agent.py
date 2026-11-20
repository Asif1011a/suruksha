"""Deterministic rules agent -- no LLM. Evaluates every rulepack in domains/suraksha/rulepacks/."""
from __future__ import annotations

import time
from pathlib import Path
from typing import ClassVar

from core.agents.base import Agent, AgentFinding, Evidence, Reason
from core.orchestrator.state import CaseState
from core.rules.engine import evaluate, load_rulepacks

RULEPACKS_DIR = Path(__file__).resolve().parent.parent / "rulepacks"

_SIGNAL_RANK = {"benign": 0, "suspicious": 1, "malicious": 2}

# A message that matches no rule is weak evidence of safety, not proof of it -- the
# rulepack only covers known scam patterns. M2's aggregator weights findings by
# confidence, so this stays low rather than reading as a confident "safe" signal.
_NO_MATCH_CONFIDENCE = 0.2


class RulesAgent(Agent):
    name = "rules"
    handles: ClassVar[set[str]] = {"text"}

    def __init__(self, rulepacks_dir: Path = RULEPACKS_DIR) -> None:
        self._rulepacks_dir = rulepacks_dir

    async def run(self, state: CaseState) -> AgentFinding:
        start = time.perf_counter()
        try:
            text = state.get("extracted_text") or ""
            rulepack = load_rulepacks(self._rulepacks_dir)
            fired = evaluate(rulepack, text, state.get("language") or "en")
        except Exception as exc:  # noqa: BLE001 -- agents never raise
            return AgentFinding(
                agent=self.name,
                signal="unknown",
                confidence=0.0,
                reasons=[],
                evidence=[],
                latency_ms=int((time.perf_counter() - start) * 1000),
                error=str(exc),
            )

        latency_ms = int((time.perf_counter() - start) * 1000)
        if not fired:
            return AgentFinding(
                agent=self.name,
                signal="benign",
                confidence=_NO_MATCH_CONFIDENCE,
                reasons=[],
                evidence=[],
                latency_ms=latency_ms,
            )

        top_signal = max(fired, key=lambda r: _SIGNAL_RANK[r.signal]).signal
        top_confidence = max(r.confidence for r in fired if r.signal == top_signal)
        return AgentFinding(
            agent=self.name,
            signal=top_signal,
            confidence=top_confidence,
            reasons=[Reason(code=r.id, message_key=r.message_key) for r in fired],
            evidence=[Evidence(source=f"rulepack:{r.source_file}#{r.id}") for r in fired],
            latency_ms=latency_ms,
        )
