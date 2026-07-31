"""Plugin registry: domain packs register Agent instances here for the orchestrator to discover."""
from __future__ import annotations

from core.agents.base import Agent

_agents: dict[str, Agent] = {}


def register(agent: Agent) -> None:
    _agents[agent.name] = agent


def get(name: str) -> Agent:
    return _agents[name]


def all_agents() -> list[Agent]:
    return list(_agents.values())


def clear() -> None:
    _agents.clear()
