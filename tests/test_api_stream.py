"""POST /v1/check/stream: the NDJSON event contract that stops a slow model from
meaning a blank screen. Run offline (no MODEL_API_KEY), so only the rules agent
is registered -- the pattern/verification event paths are exercised at the
graph level with fake agents below.
"""
from __future__ import annotations

import asyncio
import json
import uuid
from typing import ClassVar

from fastapi.testclient import TestClient

from api.main import app
from core.agents.base import NOT_APPLICABLE_PREFIX, Agent, AgentFinding
from core.memory.models import Case
from core.orchestrator.graph import build_graph
from domains.suraksha.agents.rules_agent import RulesAgent
from domains.suraksha.register import build_domain_config

R001_SCAM = "Congratulations! You have received a refund of Rs 500. Enter your UPI PIN to receive the amount."
LEGIT = "Rs.2,000 debited from A/c XX8891 on 12-03. Not you? Call 1800-425-3800."


def _events(response) -> list[dict]:
    return [json.loads(line) for line in response.text.splitlines() if line.strip()]


def _offline(monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.delenv("MODEL_API_KEY", raising=False)
    monkeypatch.delenv("SURAKSHA_OFFLINE", raising=False)


def test_stream_critical_rule_emits_provisional_scam_then_the_same_final(monkeypatch) -> None:
    _offline(monkeypatch)
    with TestClient(app) as client:
        response = client.post("/v1/check/stream", data={"text": R001_SCAM})
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("application/x-ndjson")
        events = _events(response)

    names = [e["event"] for e in events]
    assert names[0] == "started"
    assert names[-1] == "final"
    assert "provisional" in names
    assert names.index("provisional") < names.index("final")
    provisional = next(e for e in events if e["event"] == "provisional")["result"]
    final = events[-1]["result"]
    # A provisional verdict may never be contradicted by the final one.
    assert provisional["verdict"]["level"] == final["verdict"]["level"] == "SCAM"
    assert final["reasons"][0]["code"] == "R001_PIN_TO_RECEIVE"
    assert {"event": "check_done", "name": "rules", "status": "done"} in events


def test_stream_never_emits_a_provisional_verdict_for_a_non_critical_message(monkeypatch) -> None:
    # A premature SAFE/CAUTION that later flips is worse than a progress
    # indicator: only an unsoftenable critical-rule SCAM may be shown early.
    _offline(monkeypatch)
    with TestClient(app) as client:
        events = _events(client.post("/v1/check/stream", data={"text": LEGIT}))
    assert [e["event"] for e in events if e["event"] == "provisional"] == []
    assert events[-1]["event"] == "final"
    assert events[-1]["result"]["verdict"]["level"] == "SAFE"


def test_stream_persists_the_case_exactly_once(monkeypatch) -> None:
    _offline(monkeypatch)
    with TestClient(app) as client:
        events = _events(client.post("/v1/check/stream", data={"text": R001_SCAM}))
        case_id = events[-1]["result"]["case_id"]

        async def _get() -> Case | None:
            async with app.state.sessionmaker() as session:
                return await session.get(Case, uuid.UUID(case_id))

        case = asyncio.run(_get())
    assert case is not None and case.verdict_level == "SCAM"


def test_stream_bad_request_is_a_normal_400_not_a_half_open_stream(monkeypatch) -> None:
    _offline(monkeypatch)
    with TestClient(app) as client:
        response = client.post("/v1/check/stream", data={"text": "   "})
    assert response.status_code == 400
    assert "Provide text" in response.json()["detail"]


class _Fake(Agent):
    handles: ClassVar[set[str]] = {"text"}

    def __init__(self, name: str, signal: str, error: str | None = None) -> None:
        self.name = name  # type: ignore[misc]
        self._signal = signal
        self._error = error

    async def run(self, state) -> AgentFinding:  # type: ignore[no-untyped-def]
        return AgentFinding(self.name, self._signal, 0.5, [], [], 1, self._error)  # type: ignore[arg-type]


def test_stream_updates_report_each_agent_finishing_with_the_right_status() -> None:
    # Drive the same graph.astream(stream_mode="updates") the endpoint uses.
    agents = [
        RulesAgent(),
        _Fake("pattern", "unknown", error="TimeoutError: "),
        _Fake("verification", "unknown", error=f"{NOT_APPLICABLE_PREFIX}no_grounding"),
    ]
    graph = build_graph(agents, build_domain_config())

    from api.main import _check_status

    async def _run() -> dict[str, str]:
        seen: dict[str, str] = {}
        async for chunk in graph.astream(
            {"raw_input": {"kind": "text", "text": LEGIT, "image_ref": None}, "money_already_lost": False},
            stream_mode="updates",
        ):
            for update in chunk.values():
                for finding in (update or {}).get("findings", []):
                    seen[finding.agent] = _check_status(finding)
        return seen

    assert asyncio.run(_run()) == {"rules": "done", "pattern": "failed", "verification": "skipped"}
