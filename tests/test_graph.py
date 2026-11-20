"""End-to-end tests for core/orchestrator/graph.py, via the real Suraksha wiring
(domains/suraksha/register.py) plus a synthetic slow agent to exercise the
per-node timeout without needing a 5s-long test.
"""
from __future__ import annotations

import asyncio
import json
from typing import ClassVar

import pytest

from core.agents.base import Agent, AgentFinding, Reason
from core.orchestrator import graph as graph_module
from core.orchestrator.graph import DomainConfig, build_graph
from core.orchestrator.state import CaseState
from domains.suraksha.agents.pattern_agent import PatternAgent
from domains.suraksha.agents.rules_agent import RulesAgent
from domains.suraksha.register import build_domain_config, build_suraksha_graph


def _initial_state(text: str, money_already_lost: bool = False) -> dict:
    return {
        "raw_input": {"kind": "text", "text": text, "image_ref": None},
        "money_already_lost": money_already_lost,
    }


@pytest.mark.asyncio
async def test_graph_end_to_end_scam() -> None:
    wiring = await build_suraksha_graph()
    result = await wiring.graph.ainvoke(_initial_state("Enter your UPI PIN to receive the refund of Rs 500"))
    response = result["response"]
    assert response["verdict"]["level"] == "SCAM"
    assert any(r["code"] == "R001_PIN_TO_RECEIVE" for r in response["reasons"])
    assert response["action_plan"]["primary"]["url"] == "https://sancharsaathi.gov.in/sfc"


@pytest.mark.asyncio
async def test_graph_end_to_end_without_model_api_key_stays_safe_rules_only(monkeypatch) -> None:
    # No MODEL_API_KEY is set in this environment, so register.py's select_agents()
    # now skips the pattern agent entirely (unavailable at startup) rather than
    # registering it and letting every call fail into "unknown". That means a
    # benign message correctly stays SAFE, on a rules-only pipeline -- and
    # checks_run proves it was rules-only, not a full pipeline that happened to
    # agree.
    monkeypatch.delenv("MODEL_API_KEY", raising=False)
    monkeypatch.delenv("SURAKSHA_OFFLINE", raising=False)
    wiring = await build_suraksha_graph()
    result = await wiring.graph.ainvoke(
        _initial_state("Rs.2,000 debited from A/c XX8891 on 12-03. Not you? Call 1800-425-3800.")
    )
    response = result["response"]
    assert response["verdict"]["level"] == "SAFE"
    assert response["checks_run"] == ["rules"]
    assert all(f.agent != "pattern" for f in result["findings"])


def _pattern_caller(signal: str, confidence: float, reason_codes: list[str] | None = None):
    async def caller(system_prompt: str, text: str) -> str:
        return json.dumps({"signal": signal, "confidence": confidence, "reason_codes": reason_codes or []})

    return caller


def _failing_pattern_caller():
    async def caller(system_prompt: str, text: str) -> str:
        raise RuntimeError("simulated model failure")

    return caller


@pytest.mark.asyncio
async def test_graph_safe_when_both_agents_configured_and_agree() -> None:
    # With a working (mocked) pattern agent, both agents genuinely participate --
    # unlike the no-API-key case (rules-only, pattern skipped at startup) or a
    # runtime failure (pattern registered but returns "unknown"), this is the
    # full pipeline actually running and agreeing.
    agents = [RulesAgent(), PatternAgent(model_caller=_pattern_caller("benign", 0.1))]
    graph = build_graph(agents, build_domain_config())

    result = await graph.ainvoke(
        _initial_state("Rs.2,000 debited from A/c XX8891 on 12-03. Not you? Call 1800-425-3800.")
    )
    response = result["response"]
    assert response["verdict"]["level"] == "SAFE"
    assert response["reasons"] == []
    assert response["action_plan"]["primary"] is None
    assert response["checks_run"] == ["pattern", "rules"]


@pytest.mark.asyncio
async def test_graph_pattern_alone_can_drive_caution() -> None:
    # No rule fires on this text, but the pattern agent flags it -- proving the
    # aggregator genuinely fuses across agents rather than only ever reacting to
    # the rules agent.
    agents = [RulesAgent(), PatternAgent(model_caller=_pattern_caller("malicious", 1.0, ["P001_URGENCY_PRESSURE"]))]
    graph = build_graph(agents, build_domain_config())

    result = await graph.ainvoke(_initial_state("some ordinary-looking text with no rule match"))
    response = result["response"]
    assert response["verdict"]["level"] == "CAUTION"
    assert any(r["code"] == "P001_URGENCY_PRESSURE" for r in response["reasons"])


@pytest.mark.asyncio
async def test_graph_money_already_lost_routes_to_financial_loss() -> None:
    wiring = await build_suraksha_graph()
    result = await wiring.graph.ainvoke(_initial_state("irrelevant text", money_already_lost=True))
    assert result["response"]["action_plan"]["primary"]["phone"] == "1930"


class _SlowAgent(Agent):
    name = "rules"  # so the critical-override path stays inert; only "unknown" matters here
    handles: ClassVar[set[str]] = {"text"}

    async def run(self, state: CaseState) -> AgentFinding:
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
        vision_system_prompt=None,
        vision_unreadable_reason=Reason(code="V001_IMAGE_UNREADABLE", message_key="vision.image_unreadable"),
    )
    graph = build_graph([_SlowAgent()], config)

    result = await graph.ainvoke(_initial_state("anything"))

    assert len(result["findings"]) == 1
    assert result["findings"][0].signal == "unknown"
    assert result["verdict"]["level"] == "CAUTION"
    # translations is deliberately empty above -- _resolve() falls back to the
    # raw key, which is enough to prove the *right key* was chosen (the
    # "check incomplete" branch, driven by the unknown finding) without
    # depending on the real Suraksha copy tested separately below.
    assert result["response"]["reasons"] == []
    assert result["response"]["verdict_message"] == "verdict.caution_check_incomplete"
    assert result["response"]["checks_run"] == []  # the timed-out agent did not run a check


@pytest.mark.asyncio
async def test_graph_caution_with_unknown_agent_explains_check_incomplete() -> None:
    # Same scenario as above but through the real Suraksha wiring (real
    # translations), so this asserts the actual user-facing copy: a CAUTION
    # verdict with zero reasons must never pair with "Some red flags were
    # found" (verdict.caution) -- that's the exact contradiction reported live.
    agents = [RulesAgent(), PatternAgent(model_caller=_failing_pattern_caller())]
    graph = build_graph(agents, build_domain_config())

    result = await graph.ainvoke(
        _initial_state("Rs.2,000 debited from A/c XX8891 on 12-03. Not you? Call 1800-425-3800.")
    )
    response = result["response"]
    assert response["verdict"]["level"] == "CAUTION"
    assert response["reasons"] == []
    assert response["verdict_message"] != "Some red flags were found. Proceed with caution."
    assert "couldn't fully check" in response["verdict_message"]


@pytest.mark.asyncio
async def test_graph_caution_with_no_reasons_and_no_unknown_agent_still_explains_why() -> None:
    # CAUTION reached purely through weighted fusion (no agent returned
    # "unknown") but with an empty reasons list -- e.g. the pattern agent
    # emitting a non-benign signal with no reason codes. This must get the
    # weaker, honest fallback copy, not "check incomplete" (nothing failed)
    # and not the false "some red flags were found" default.
    agents = [RulesAgent(), PatternAgent(model_caller=_pattern_caller("malicious", 1.0, []))]
    graph = build_graph(agents, build_domain_config())

    result = await graph.ainvoke(_initial_state("some ordinary-looking text with no rule match"))
    response = result["response"]
    assert response["verdict"]["level"] == "CAUTION"
    assert response["reasons"] == []
    assert all(f.signal != "unknown" for f in result["findings"])
    assert response["verdict_message"] != "Some red flags were found. Proceed with caution."
    assert "ambiguous signals" in response["verdict_message"]
