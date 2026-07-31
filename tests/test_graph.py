"""End-to-end tests for core/orchestrator/graph.py, via the real Suraksha wiring
(domains/suraksha/register.py) plus a synthetic slow agent to exercise the
per-node timeout without needing a 2.5s-long test.
"""
from __future__ import annotations

import asyncio
from typing import ClassVar

import pytest

from core.agents.base import Agent, AgentFinding
from core.orchestrator import graph as graph_module
from core.orchestrator.graph import DomainConfig, build_graph
from domains.suraksha.register import build_suraksha_graph


def _initial_state(text: str, money_already_lost: bool = False) -> dict:
    return {
        "raw_input": {"kind": "text", "text": text, "image_ref": None},
        "money_already_lost": money_already_lost,
    }


@pytest.mark.asyncio
async def test_graph_end_to_end_scam() -> None:
    result = await build_suraksha_graph().ainvoke(
        _initial_state("Enter your UPI PIN to receive the refund of Rs 500")
    )
    response = result["response"]
    assert response["verdict"]["level"] == "SCAM"
    assert any(r["code"] == "R001_PIN_TO_RECEIVE" for r in response["reasons"])
    assert response["action_plan"]["primary"]["url"] == "https://sancharsaathi.gov.in/sfc"


@pytest.mark.asyncio
async def test_graph_end_to_end_safe() -> None:
    result = await build_suraksha_graph().ainvoke(
        _initial_state("Rs.2,000 debited from A/c XX8891 on 12-03. Not you? Call 1800-425-3800.")
    )
    response = result["response"]
    assert response["verdict"]["level"] == "SAFE"
    assert response["reasons"] == []
    assert response["action_plan"]["primary"] is None


@pytest.mark.asyncio
async def test_graph_money_already_lost_routes_to_financial_loss() -> None:
    result = await build_suraksha_graph().ainvoke(_initial_state("irrelevant text", money_already_lost=True))
    assert result["response"]["action_plan"]["primary"]["phone"] == "1930"


class _SlowAgent(Agent):
    name = "rules"  # so the critical-override path stays inert; only "unknown" matters here
    handles: ClassVar[set[str]] = {"text"}

    async def run(self, state: dict) -> AgentFinding:
        await asyncio.sleep(0.3)
        return AgentFinding(agent=self.name, signal="malicious", confidence=1.0, reasons=[], evidence=[], latency_ms=300)


@pytest.mark.asyncio
async def test_graph_agent_timeout_yields_unknown_and_caution_floor(monkeypatch) -> None:
    monkeypatch.setattr(graph_module, "_AGENT_TIMEOUT_SECONDS", 0.05)

    config = DomainConfig(
        router=lambda state: {"primary": None, "secondary": None, "checklist": []},
        translations={"en": {}},
        official_channels={},
        static_fallback={"verdict": {"level": "CAUTION", "score": None}, "reasons": [], "action_plan": {}},
    )
    graph = build_graph([_SlowAgent()], config)

    result = await graph.ainvoke(_initial_state("anything"))

    assert len(result["findings"]) == 1
    assert result["findings"][0].signal == "unknown"
    assert result["verdict"]["level"] == "CAUTION"
