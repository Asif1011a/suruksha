"""Wires the Suraksha domain pack into the Core (see docs/suraksha-architecture.md §1)."""
from __future__ import annotations

import json
from pathlib import Path

from core.agents import registry
from core.orchestrator.graph import DomainConfig, build_graph
from domains.suraksha.agents.reporting_agent import route
from domains.suraksha.agents.rules_agent import RulesAgent
from domains.suraksha.constants import OFFICIAL_CHANNELS, STATIC_FALLBACK_RESPONSE

_I18N_PATH = Path(__file__).resolve().parent / "i18n" / "en.json"


def _load_translations() -> dict:
    with open(_I18N_PATH, encoding="utf-8") as f:
        return json.load(f)


def build_suraksha_graph():
    registry.clear()
    agents = [RulesAgent()]
    for agent in agents:
        registry.register(agent)

    config = DomainConfig(
        router=route,
        translations=_load_translations(),
        official_channels=OFFICIAL_CHANNELS,
        static_fallback=STATIC_FALLBACK_RESPONSE,
    )
    return build_graph(agents, config)
