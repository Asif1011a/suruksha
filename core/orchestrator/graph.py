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

from core.agents.base import Agent, AgentFinding, Reason, is_failed
from core.guardrails.output_validator import validate
from core.language.detect import detect_language
from core.orchestrator.aggregator import aggregate
from core.orchestrator.state import CaseState, Entities
from core.vision.extract import VisionCaller, extract

# Must stay above every individual agent's own internal call timeout (pattern
# agent: domains/suraksha/agents/pattern_agent.py::_MODEL_TIMEOUT_SECONDS,
# currently 4.0s) -- this is a generic backstop, not the primary timeout. If
# it were <= an agent's internal timeout, this wrapper would always win the
# race and the agent's own, more specific "model call timed out" error
# message would never actually be produced; the agent would look like it
# just silently vanished instead. Vision extraction (core/vision/extract.py)
# runs inside the normalize node, before any agent node, so it isn't wrapped
# by this constant at all -- its own _VISION_TIMEOUT_SECONDS is self-contained.
#
# Raised 5.0 -> 8.0 for M6: the verification agent makes two sequential network
# calls (embed the message, then generate), with its own inner budget of 6.5s
# (domains/suraksha/agents/verification_agent.py::_TOTAL_TIMEOUT_SECONDS). The
# pattern agent's inner 4.0s is unchanged; the worst case a user waits only
# grows when verification is registered AND genuinely slow.
_AGENT_TIMEOUT_SECONDS = 8.0

_DEFAULT_ENTITIES: Entities = {
    "urls": [],
    "upi_vpas": [],
    "phone_numbers": [],
    "amounts": [],
    "claimed_sender": None,
}


_USER_SELECTABLE_LANGUAGES = {"en", "ta", "hi"}
_FALLBACK_LANGUAGE = "en"


def language_for(state: CaseState, text: str) -> str:
    """The user's explicit choice if they made one, else detection on `text`."""
    hint = state.get("language_hint")
    if hint in _USER_SELECTABLE_LANGUAGES:
        return str(hint)
    return detect_language(text)


@dataclass
class DomainConfig:
    router: Callable[[CaseState], dict]
    translations: dict
    official_channels: dict
    static_fallback: dict
    # None means the vision path is unavailable (no MODEL_API_KEY / offline) --
    # see domains/suraksha/register.py::select_agents for the same pattern
    # applied to the pattern agent. api/main.py checks this proactively and
    # refuses image uploads before they ever reach the graph; reaching
    # normalize_node with an image and no prompt configured (e.g. a caller that
    # skipped that check) still degrades gracefully via vision_unreadable_reason
    # rather than crashing.
    vision_system_prompt: str | None
    vision_unreadable_reason: Reason
    # Async source of the urls actually present in the ingested RAG corpus --
    # the second allowlist the output validator applies to citations only.
    # None = no corpus: any citation carrying a url fails validation.
    citation_urls: Callable[[], Coroutine[Any, Any, set[str]]] | None = None


async def ingest_node(state: CaseState) -> dict:
    return {
        "case_id": str(uuid.uuid4()),
        "trace_id": str(uuid.uuid4()),
        "findings": [],
        "verdict": None,
        "action_plan": None,
        "response": None,
    }


def make_normalize_node(
    config: DomainConfig, vision_caller: VisionCaller | None = None
) -> Callable[[CaseState], Coroutine[Any, Any, dict]]:
    async def node(state: CaseState) -> dict:
        raw_input = state.get("raw_input") or {}

        if raw_input.get("kind") != "image":
            text = raw_input.get("text") or ""
            return {
                "language": language_for(state, text),
                "extracted_text": text,
                "entities": dict(_DEFAULT_ENTITIES),
            }

        image_bytes = raw_input.get("image_bytes")
        image_mime_type = raw_input.get("image_mime_type")
        # Clear the image out of raw_input either way -- extraction happens at
        # most once per request, and per the M1 privacy decision the image
        # itself is never persisted, only whatever text comes out of this node.
        cleared_raw_input = {**raw_input, "image_bytes": None, "image_mime_type": None}

        if config.vision_system_prompt is None or image_bytes is None or image_mime_type is None:
            vision_finding = AgentFinding(
                agent="vision",
                signal="unknown",
                confidence=0.0,
                reasons=[config.vision_unreadable_reason],
                evidence=[],
                latency_ms=0,
                error="vision unavailable",
            )
            return {
                "raw_input": cleared_raw_input,
                "language": language_for(state, ""),
                "extracted_text": "",
                "entities": dict(_DEFAULT_ENTITIES),
                "findings": [vision_finding],
            }

        result = await extract(image_bytes, image_mime_type, config.vision_system_prompt, caller=vision_caller)

        if result.error is not None:
            vision_finding = AgentFinding(
                agent="vision",
                signal="unknown",
                confidence=0.0,
                reasons=[config.vision_unreadable_reason],
                evidence=[],
                latency_ms=0,
                error=result.error,
            )
            return {
                "raw_input": cleared_raw_input,
                "language": language_for(state, ""),
                "extracted_text": "",
                "entities": dict(_DEFAULT_ENTITIES),
                "findings": [vision_finding],
            }

        entities = {**_DEFAULT_ENTITIES, **{k: v for k, v in result.entities.items() if k in _DEFAULT_ENTITIES}}
        return {
            "raw_input": cleared_raw_input,
            "language": language_for(state, result.extracted_text),
            "extracted_text": result.extracted_text,
            "entities": entities,
        }

    return node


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
    # language -> English -> the raw key: a missing translation degrades to
    # English, never to a bare "verdict.scam" in front of a user.
    template = translations.get(language, {}).get(key) or translations.get(_FALLBACK_LANGUAGE, {}).get(key, key)
    try:
        return template.format(**params)
    except (KeyError, IndexError):
        return template


def make_respond_node(config: DomainConfig) -> Callable[[CaseState], Coroutine[Any, Any, dict]]:
    allowed_urls = {c["url"] for c in config.official_channels.values() if c.get("url")}
    allowed_phones = {c["phone"] for c in config.official_channels.values() if c.get("phone")}
    allowed_names = {c["name"] for c in config.official_channels.values() if c.get("name")}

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
        # Only checks that actually produced a result. An agent that timed out or
        # errored did NOT run a check -- listing it would tell the user (and the
        # UI's "Checks run:" line) that an AI analysis happened when it didn't
        # (seen live: both model calls timed out, yet checks_run still named them).
        # Not-applicable agents are likewise absent: they had nothing to check.
        checks_run = sorted({finding.agent for finding in state["findings"] if finding.signal != "unknown"})

        # A CAUTION verdict with an empty reasons list would otherwise pair a
        # warning icon with "Some red flags were found" (verdict.caution) even
        # though none did -- self-contradictory. CAUTION with zero reasons is
        # reachable by design (the aggregator's unknown-floor and
        # unanimous-suspicion-floor safety properties can each produce it), so
        # it must say plainly why, not be hidden. An agent returning
        # signal="unknown" is the diagnosable case (something failed); anything
        # else that lands on CAUTION with no reasons gets a strictly weaker,
        # honest fallback instead of the (false) "some red flags were found" copy.
        if verdict["level"] == "CAUTION" and not reasons:
            has_unknown = any(is_failed(f) for f in state["findings"])
            verdict_message_key = "verdict.caution_check_incomplete" if has_unknown else "verdict.caution_unspecified"
        else:
            verdict_message_key = f"verdict.{verdict['level'].lower()}"

        # Citations: only evidence flagged citable (RAG corpus documents), deduped.
        # The field stays named `url` -- the validator's invariant is "no
        # unvalidated URL reaches a user", not "check fields called url". Under
        # "citations" it checks against a second allowlist: the urls actually
        # present in the ingested corpus (config.citation_urls), never against
        # the reporting-channel list, so a corpus URL can't pass as a channel.
        citations: list[dict] = []
        for finding in state["findings"]:
            for ev in finding.evidence:
                entry = {"source": ev.source, "url": ev.url}
                if ev.citable and entry not in citations:
                    citations.append(entry)
        citation_urls: set[str] = set()
        if any(c["url"] for c in citations) and config.citation_urls is not None:
            citation_urls = await config.citation_urls()

        response = {
            "language": language,
            "verdict": {"level": verdict["level"], "score": verdict["score"]},
            "verdict_message": _resolve(verdict_message_key, {}, config.translations, language),
            "reasons": reasons,
            "action_plan": {**action_plan, "checklist": resolved_checklist},
            "checks_run": checks_run,
            "citations": citations,
        }

        if not validate(
            response, allowed_urls, allowed_phones, citation_urls=citation_urls, allowed_names=allowed_names
        ):
            response = config.static_fallback

        return {"response": response}

    return node


def build_graph(agents: list[Agent], config: DomainConfig, vision_caller: VisionCaller | None = None):
    g = StateGraph(CaseState)
    g.add_node("ingest", ingest_node)
    g.add_node("normalize", make_normalize_node(config, vision_caller))  # type: ignore[arg-type]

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
