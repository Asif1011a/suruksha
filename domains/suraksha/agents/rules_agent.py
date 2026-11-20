"""Deterministic rules agent -- no LLM. Evaluates every rulepack in domains/suraksha/rulepacks/."""
from __future__ import annotations

import time
from pathlib import Path
from typing import ClassVar

from core.agents.base import Agent, AgentFinding, Evidence, Reason
from core.language.detect import detect_language
from core.orchestrator.state import CaseState
from core.rules.engine import FiredRule, evaluate, load_rulepacks

RULEPACKS_DIR = Path(__file__).resolve().parent.parent / "rulepacks"

_SIGNAL_RANK = {"benign": 0, "suspicious": 1, "malicious": 2}

# A message that matches no rule is weak evidence of safety, not proof of it -- the
# rulepack only covers known scam patterns. M2's aggregator weights findings by
# confidence, so this stays low rather than reading as a confident "safe" signal.
_NO_MATCH_CONFIDENCE = 0.2


def _evaluate_for_languages(rulepack: list[dict], text: str, state: CaseState) -> list[FiredRule]:
    """Evaluate under the state's language AND the language detected from the
    text, merging what fires.

    `state["language"]` can be the user's explicit choice (it controls the
    output language), and a user can choose wrongly -- or detection can be wrong
    the other way. If the choice also decided which rule variants run, picking
    the wrong language would silently remove detection and a scam would come back
    SAFE (found by driving the UI: Hindi scam text with "Tamil" selected). So an
    override only ever ADDS coverage; it never subtracts the variants that
    detection alone would have run.
    """
    chosen = state.get("language") or "en"
    languages = [chosen]
    detected = detect_language(text)
    if detected != chosen:
        languages.append(detected)

    fired: dict[str, FiredRule] = {}
    for language in languages:
        for rule in evaluate(rulepack, text, language):
            fired.setdefault(rule.id, rule)
    return list(fired.values())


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
            fired = _evaluate_for_languages(rulepack, text, state)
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
