"""Integration tests for core/evals/harness.py against a small in-memory case
set and a real (rules-only) graph -- not the full 120-case golden set, which
evals/run_evals.py exercises directly.
"""
from __future__ import annotations

from typing import ClassVar

import pytest

from core.agents.base import Agent, AgentFinding, Reason
from core.evals.harness import load_golden_cases, run_eval
from core.orchestrator.graph import DomainConfig, build_graph
from core.orchestrator.state import CaseState
from domains.suraksha.agents.rules_agent import RulesAgent
from domains.suraksha.constants import (
    EVIDENCE_CHECKLIST,
    OFFICIAL_CHANNELS,
    STATIC_FALLBACK_RESPONSE,
)

_CASES = [
    {"id": "t1", "input": "Enter your UPI PIN to receive the refund of Rs 500", "lang": "en", "label": "scam", "category": "upi_pin"},
    {"id": "t2", "input": "Rs.2,000 debited from A/c XX8891 on 12-03.", "lang": "en", "label": "legit", "category": "bank_alert_legit"},
]


def _config() -> DomainConfig:
    def router(state: CaseState) -> dict:
        return {"primary": None, "secondary": None, "checklist": EVIDENCE_CHECKLIST}

    return DomainConfig(
        router=router,
        translations={"en": {}},
        official_channels=OFFICIAL_CHANNELS,
        static_fallback=STATIC_FALLBACK_RESPONSE,
        vision_system_prompt=None,
        vision_unreadable_reason=Reason(code="V001_IMAGE_UNREADABLE", message_key="vision.image_unreadable"),
    )


def test_load_golden_cases_parses_jsonl(tmp_path) -> None:
    path = tmp_path / "cases.jsonl"
    path.write_text('{"id":"a"}\n\n{"id":"b"}\n', encoding="utf-8")
    cases = load_golden_cases(path)
    assert [c["id"] for c in cases] == ["a", "b"]


@pytest.mark.asyncio
async def test_run_eval_produces_one_result_per_case() -> None:
    graph = build_graph([RulesAgent()], _config())
    results = await run_eval(graph, _CASES)

    assert [r.case_id for r in results] == ["t1", "t2"]
    assert results[0].true_label == "scam"
    assert results[0].verdict_level == "SCAM"
    assert results[0].predicted == "scam"
    assert results[1].predicted == "legit"
    assert results[0].abstained is False
    assert results[1].abstained is False


class _UnknownAgent(Agent):
    name = "pattern"
    handles: ClassVar[set[str]] = {"text"}

    async def run(self, state: CaseState) -> AgentFinding:
        return AgentFinding(agent=self.name, signal="unknown", confidence=0.0, reasons=[], evidence=[], latency_ms=5, error="boom")


@pytest.mark.asyncio
async def test_run_eval_marks_abstained_when_a_finding_is_unknown() -> None:
    graph = build_graph([RulesAgent(), _UnknownAgent()], _config())
    results = await run_eval(graph, [_CASES[1]])  # legit case, no rule fires

    assert results[0].abstained is True
    # Still floors to CAUTION per the aggregator's fail-safe -- abstained is
    # about scoring, not about the verdict itself.
    assert results[0].verdict_level == "CAUTION"
