"""Wires the Suraksha domain pack into the Core (see docs/suraksha-architecture.md §1)."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, NamedTuple

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from core.agents import registry
from core.agents.base import Agent, Reason
from core.llm_provider import check_model_availability
from core.orchestrator.graph import DomainConfig, build_graph
from core.rag.embedding import embedding_configured
from core.rag.retrieve import corpus_size, corpus_urls
from domains.suraksha.agents.pattern_agent import DEFAULT_MODEL_NAME, PatternAgent
from domains.suraksha.agents.reporting_agent import route
from domains.suraksha.agents.rules_agent import RulesAgent
from domains.suraksha.agents.verification_agent import VerificationAgent
from domains.suraksha.constants import OFFICIAL_CHANNELS, STATIC_FALLBACK_RESPONSE

logger = logging.getLogger(__name__)

_PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
_I18N_DIR = Path(__file__).resolve().parent / "i18n"

_DEFAULT_PROVIDER = "gemini"

_VISION_UNREADABLE_REASON = Reason(code="V001_IMAGE_UNREADABLE", message_key="vision.image_unreadable")


def _load_translations() -> dict:
    """Merge every i18n/<lang>.json (each file is keyed by its language code at
    the top level, e.g. {"ta": {...}}). English is the fallback language."""
    merged: dict = {}
    for path in sorted(_I18N_DIR.glob("*.json")):
        with open(path, encoding="utf-8") as f:
            merged.update(json.load(f))
    return merged


def _load_vision_prompt() -> str:
    return (_PROMPTS_DIR / "vision.md").read_text(encoding="utf-8")


def llm_available() -> bool:
    """Shared availability check for every LLM-backed capability (the pattern
    agent, the vision extractor) -- same env config, same unavailable-at-startup
    reasoning: SURAKSHA_OFFLINE=1 is an explicit opt-out and wins even if a key
    happens to be present; otherwise it comes down to whether MODEL_API_KEY is
    set at all.
    """
    if os.environ.get("SURAKSHA_OFFLINE") == "1":
        return False
    return bool(os.environ.get("MODEL_API_KEY"))


def build_domain_config(
    vision_enabled: bool | None = None, sessionmaker: async_sessionmaker[AsyncSession] | None = None
) -> DomainConfig:
    if vision_enabled is None:
        # Standalone/test callers that don't care about the live model check
        # (e.g. build_graph(agents, build_domain_config()) with a manually
        # constructed, mocked PatternAgent) fall back to the cheap sync gate.
        # build_suraksha_graph() below always passes the live-checked result
        # explicitly instead of relying on this default.
        vision_enabled = llm_available()
    return DomainConfig(
        router=route,
        translations=_load_translations(),
        official_channels=OFFICIAL_CHANNELS,
        static_fallback=STATIC_FALLBACK_RESPONSE,
        vision_system_prompt=_load_vision_prompt() if vision_enabled else None,
        vision_unreadable_reason=_VISION_UNREADABLE_REASON,
        citation_urls=(lambda: corpus_urls(sessionmaker)) if sessionmaker is not None else None,
    )


def _no_key_reason() -> str:
    return "SURAKSHA_OFFLINE=1" if os.environ.get("SURAKSHA_OFFLINE") == "1" else "MODEL_API_KEY not set"


def select_agents() -> list[Agent]:
    """Which agents to register this run.

    Distinguishes *unavailable at startup* from *failed at runtime*:
    - Unavailable at startup (no MODEL_API_KEY, or SURAKSHA_OFFLINE=1): the LLM
      agent is skipped entirely -- it's never added to the graph, so it never
      contributes an "unknown" finding and never floors the verdict at CAUTION.
      The system runs rules-only, honestly, rather than every check silently
      degrading because of a missing credential.
    - Failed at runtime (the agent IS registered and configured, but a specific
      call times out, errors, or returns something unparseable): unchanged --
      still signal="unknown", still floors the verdict at CAUTION. That's a real
      operational hiccup on a system that's supposed to be working, and the
      aggregator's fail-safe is correct to react to it.

    Logs loudly (WARNING, so it's visible even with no logging config) so a
    degraded, rules-only startup is never silent. The vision path follows the
    exact same rule (see build_domain_config's vision_system_prompt) but isn't
    an "agent" to register -- it's checked directly by api/main.py before
    accepting an image upload at all.
    """
    agents: list[Agent] = [RulesAgent()]

    if not llm_available():
        logger.warning("suraksha: %s -- pattern agent (LLM) and vision extraction not available", _no_key_reason())
    else:
        agents.append(PatternAgent())

    logger.warning("suraksha: active agents = %s", [a.name for a in agents])
    return agents


class SurakshaGraph(NamedTuple):
    graph: Any
    active_agents: list[str]
    vision_available: bool
    # None when healthy. Set either when no key is configured at all (mirrors
    # select_agents()'s own reason string) or when a key IS configured but the
    # live check below found the specific MODEL_NAME unreachable. Exposed via
    # GET /healthz so a degraded startup is diagnosable, not just visible.
    degraded_reason: str | None
    # A graph of the rules agent alone (microseconds, no model): lets the API's
    # streaming endpoint surface a critical-rule SCAM immediately instead of
    # after the slowest model call. None only when constructed by hand in tests.
    rules_graph: Any = None


async def build_suraksha_graph(sessionmaker: async_sessionmaker[AsyncSession] | None = None) -> SurakshaGraph:
    """Same unavailable-at-startup vs failed-at-runtime split as
    select_agents(), extended one level deeper: a *present* MODEL_API_KEY is
    no longer taken on faith. A live, one-time check (core/llm_provider.py)
    confirms the configured MODEL_NAME actually exists for that key before the
    pattern agent is registered or vision is enabled. Without this, a stale or
    misspelled MODEL_NAME would register the pattern agent successfully and
    then 404 on every single request from then on -- silently degrading every
    check to signal="unknown" (CAUTION floor) instead of failing once, loudly,
    here. select_agents() itself is unchanged and still does the cheap,
    no-network gate on its own -- this only ever *removes* the pattern agent
    it already added, never adds one back.
    """
    registry.clear()
    agents = select_agents()

    degraded_reason: str | None
    if not any(a.name == "pattern" for a in agents):
        degraded_reason = _no_key_reason()
    else:
        degraded_reason = None
        provider = os.environ.get("MODEL_PROVIDER") or _DEFAULT_PROVIDER
        model_name = os.environ.get("MODEL_NAME") or DEFAULT_MODEL_NAME
        api_key = os.environ.get("MODEL_API_KEY", "")
        available, reason = await check_model_availability(provider, model_name, api_key)
        if not available:
            degraded_reason = reason
            agents = [a for a in agents if a.name != "pattern"]
            logger.warning("suraksha: %s -- pattern agent (LLM) and vision extraction not available", reason)

    # The verification (RAG) agent is a third, strictly optional capability:
    # registered only when the LLM stack is healthy (pattern survived the
    # live check above), an embedding model is configured, AND the corpus is
    # non-empty. Anything less and it is simply absent -- never a registered
    # agent that returns "unknown" for every request. Needs a DB handle,
    # which is why this function now optionally takes the app's sessionmaker.
    if sessionmaker is not None and any(a.name == "pattern" for a in agents) and embedding_configured():
        try:
            size = await corpus_size(sessionmaker)
        except Exception as exc:  # noqa: BLE001 -- a DB hiccup must not take the whole app down
            logger.warning("suraksha: could not read the RAG corpus (%s: %s) -- verification agent not registered", type(exc).__name__, exc)
            size = 0
        if size > 0:
            agents.append(VerificationAgent(sessionmaker))
            logger.warning("suraksha: verification agent registered (%d corpus chunk(s)) -- active agents = %s", size, [a.name for a in agents])
        else:
            logger.warning("suraksha: corpus is empty -- verification agent not registered (run `python -m suraksha ingest <dir>`)")

    for agent in agents:
        registry.register(agent)

    vision_enabled = any(a.name == "pattern" for a in agents)
    config = build_domain_config(vision_enabled, sessionmaker)
    graph = build_graph(agents, config)
    rules_graph = build_graph([RulesAgent()], config)
    return SurakshaGraph(
        graph=graph,
        active_agents=[a.name for a in agents],
        vision_available=vision_enabled,
        degraded_reason=degraded_reason,
        rules_graph=rules_graph,
    )
