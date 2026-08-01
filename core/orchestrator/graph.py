"""LangGraph graph builder wiring ingest -> normalize -> parallel agent fan-out ->
aggregate -> reporting_router -> respond (see docs/suraksha-architecture.md §4).

Agents are passed in, never imported -- this module has zero knowledge of Suraksha.
The router, translations, official-channel allowlist, and static fallback response
are domain-specific too, so they travel the same way, bundled in DomainConfig.

Deviation from the doc: `g.compile()` takes no checkpointer here. Postgres-backed
checkpointing (resumable graph runs) wasn't asked for in M2's scope and adds a
second async Postgres wiring path alongside core/memory/repo.py's -- left for
whenever resumability is actually needed.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from langgraph.graph import END, START, StateGraph

from core.agents.base import Agent, AgentFinding
from core.guardrails.output_validator import validate
from core.orchestrator.aggregator import aggregate
from core.orchestrator.state import CaseState

_AGENT_TIMEOUT_SECONDS = 2.5


@dataclass
class DomainConfig:
    router: Callable[[CaseState], dict]
    translations: dict
    official_channels: dict
    static_fallback: dict


async def ingest_node(state: CaseState) -> dict:
    return {
        "case_id": str(uuid.uuid4()),
        "trace_id": str(uuid.uuid4()),
        "findings": [],
        "verdict": None,
        "action_plan": None,
        "response": None,
    }


async def normalize_node(state: CaseState) -> dict:
    raw_input = state.get("raw_input") or {}
    return {
        "language": "en",
        "extracted_text": raw_input.get("text") or "",
        "entities": {
            "urls": [],
            "upi_vpas": [],
            "phone_numbers": [],
            "amounts": [],
            "claimed_sender": None,
        },
    }


def make_agent_node(agent: Agent) -> Callable[[CaseState], Coroutine[Any, Any, dict]]:
    async def node(state: CaseState) -> dict:
        start = time.perf_counter()
        try:
            finding = await asyncio.wait_for(agent.run(state), timeout=_AGENT_TIMEOUT_SECONDS)
        except Exception as exc:  # noqa: BLE001 -- the graph degrades, it does not crash
            finding = AgentFinding(
                agent=agent.name,
                signal="unknown",
                confidence=0.0,
                reasons=[],
                evidence=[],
                latency_ms=int((time.perf_counter() - start) * 1000),
                error=f"{type(exc).__name__}: {exc}",
            )
        return {"findings": [finding]}

    return node


async def aggregate_node(state: CaseState) -> dict:
    verdict = aggregate(state["findings"])
    return {"verdict": {"level": verdict.level, "score": verdict.score, "driver": verdict.driver}}


def make_reporting_router_node(router: Callable[[CaseState], dict]) -> Callable[[CaseState], Coroutine[Any, Any, dict]]:
    async def node(state: CaseState) -> dict:
        return {"action_plan": router(state)}

    return node


def _resolve(key: str, params: dict, translations: dict, language: str) -> str:
    template = translations.get(language, {}).get(key, key)
    try:
        return template.format(**params)
    except (KeyError, IndexError):
        return template


def make_respond_node(config: DomainConfig) -> Callable[[CaseState], Coroutine[Any, Any, dict]]:
    allowed_urls = {c["url"] for c in config.official_channels.values() if c.get("url")}
    allowed_phones = {c["phone"] for c in config.official_channels.values() if c.get("phone")}

    async def node(state: CaseState) -> dict:
        language = state.get("language") or "en"
        verdict = state.get("verdict") or {"level": "CAUTION", "score": None, "driver": "fusion"}

        reasons = [
            {"code": reason.code, "message": _resolve(reason.message_key, reason.params, config.translations, language)}
            for finding in state["findings"]
            for reason in finding.reasons
        ]

        action_plan = state.get("action_plan") or {"primary": None, "secondary": None, "checklist": []}
        resolved_checklist = [
            _resolve(item_key, {}, config.translations, language) for item_key in action_plan.get("checklist", [])
        ]

        # Which agents actually participated in this run -- registered-but-skipped
        # agents (see domains/suraksha/register.py::select_agents) never appear
        # here, so a rules-only response is never presented as if the full
        # pipeline ran.
        checks_run = sorted({finding.agent for finding in state["findings"]})

        response = {
            "verdict": {"level": verdict["level"], "score": verdict["score"]},
            "verdict_message": _resolve(f"verdict.{verdict['level'].lower()}", {}, config.translations, language),
            "reasons": reasons,
            "action_plan": {**action_plan, "checklist": resolved_checklist},
            "checks_run": checks_run,
        }

        if not validate(response, allowed_urls, allowed_phones):
            response = config.static_fallback

        return {"response": response}

    return node


def build_graph(agents: list[Agent], config: DomainConfig):
    g = StateGraph(CaseState)
    g.add_node("ingest", ingest_node)
    g.add_node("normalize", normalize_node)

    for a in agents:
        # LangGraph's add_node overloads resolve against StateGraph's Never-parameterized
        # stub here rather than CaseState; runtime accepts a plain async callable fine
        # (verified in tests/test_graph.py), this is a stub-resolution gap, not a real bug.
        g.add_node(a.name, make_agent_node(a))  # type: ignore[arg-type]

    g.add_node("aggregate", aggregate_node)
    g.add_node("reporting_router", make_reporting_router_node(config.router))  # type: ignore[arg-type]
    g.add_node("respond", make_respond_node(config))  # type: ignore[arg-type]

    g.add_edge(START, "ingest")
    g.add_edge("ingest", "normalize")

    for a in agents:
        g.add_edge("normalize", a.name)
        g.add_edge(a.name, "aggregate")

    g.add_edge("aggregate", "reporting_router")
    g.add_edge("reporting_router", "respond")
    g.add_edge("respond", END)
    return g.compile()
