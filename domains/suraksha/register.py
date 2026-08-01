"""Wires the Suraksha domain pack into the Core (see docs/suraksha-architecture.md §1)."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, NamedTuple

from core.agents import registry
from core.agents.base import Agent
from core.orchestrator.graph import DomainConfig, build_graph
from domains.suraksha.agents.pattern_agent import PatternAgent
from domains.suraksha.agents.reporting_agent import route
from domains.suraksha.agents.rules_agent import RulesAgent
from domains.suraksha.constants import OFFICIAL_CHANNELS, STATIC_FALLBACK_RESPONSE

logger = logging.getLogger(__name__)

_I18N_PATH = Path(__file__).resolve().parent / "i18n" / "en.json"


def _load_translations() -> dict:
    with open(_I18N_PATH, encoding="utf-8") as f:
        return json.load(f)


def build_domain_config() -> DomainConfig:
    return DomainConfig(
        router=route,
        translations=_load_translations(),
        official_channels=OFFICIAL_CHANNELS,
        static_fallback=STATIC_FALLBACK_RESPONSE,
    )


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
    degraded, rules-only startup is never silent.
    """
    agents: list[Agent] = [RulesAgent()]

    offline = os.environ.get("SURAKSHA_OFFLINE") == "1"
    has_key = bool(os.environ.get("MODEL_API_KEY"))

    if offline:
        logger.warning("suraksha: SURAKSHA_OFFLINE=1 -- pattern agent (LLM) not registered")
    elif not has_key:
        logger.warning("suraksha: MODEL_API_KEY not set -- pattern agent (LLM) not registered")
    else:
        agents.append(PatternAgent())

    logger.warning("suraksha: active agents = %s", [a.name for a in agents])
    return agents


class SurakshaGraph(NamedTuple):
    graph: Any
    active_agents: list[str]


def build_suraksha_graph() -> SurakshaGraph:
    registry.clear()
    agents = select_agents()
    for agent in agents:
        registry.register(agent)

    graph = build_graph(agents, build_domain_config())
    return SurakshaGraph(graph=graph, active_agents=[a.name for a in agents])
