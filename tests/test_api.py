"""Endpoint round-trip against an in-memory SQLite test DB, and the store_text
contract: raw text is persisted only when the caller opts in.
"""
from __future__ import annotations

import asyncio
import uuid

from fastapi.testclient import TestClient

from api.main import app
from core.memory.models import Case


def _fetch_case(case_id: str) -> Case | None:
    async def _get() -> Case | None:
        async with app.state.sessionmaker() as session:
            return await session.get(Case, uuid.UUID(case_id))

    return asyncio.run(_get())


def test_healthz_reports_degraded_without_pattern_agent(monkeypatch) -> None:
    # No MODEL_API_KEY set in this environment -> register.py skips the pattern
    # agent, so /healthz should honestly report rules-only, degraded status.
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.delenv("MODEL_API_KEY", raising=False)
    monkeypatch.delenv("SURAKSHA_OFFLINE", raising=False)
    with TestClient(app) as client:
        response = client.get("/healthz")
        assert response.status_code == 200
        assert response.json() == {"status": "degraded", "active_agents": ["rules"]}


def test_healthz_reports_ok_when_pattern_agent_configured(monkeypatch) -> None:
    # Constructing PatternAgent only reads the prompt file off disk and stores
    # env-var-driven config for later -- it never calls the model API, so this
    # is safe to test without hitting a real network endpoint.
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.setenv("MODEL_API_KEY", "test-key-not-a-real-credential")
    monkeypatch.delenv("SURAKSHA_OFFLINE", raising=False)
    with TestClient(app) as client:
        response = client.get("/healthz")
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "ok"
        assert set(body["active_agents"]) == {"rules", "pattern"}


def test_check_endpoint_returns_fused_verdict(monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.setenv("USER_HASH_SALT", "test-salt")

    with TestClient(app) as client:
        response = client.post(
            "/v1/check",
            json={"text": "Enter your UPI PIN to receive the refund of Rs 500"},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["verdict"]["level"] == "SCAM"
        assert any(r["code"] == "R001_PIN_TO_RECEIVE" for r in body["reasons"])
        assert body["action_plan"]["primary"]["url"] == "https://sancharsaathi.gov.in/sfc"
        # M1's raw-signal caveat is gone from the M2 response shape.
        assert "note" not in body
        assert "signal" not in body

        case = _fetch_case(body["case_id"])
        assert case is not None
        assert case.trace_id == body["trace_id"]
        assert case.verdict_level == "SCAM"
        assert case.user_hash  # non-empty, never the raw client_id


def test_check_endpoint_money_already_lost(monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")

    with TestClient(app) as client:
        response = client.post(
            "/v1/check",
            json={"text": "irrelevant text", "money_already_lost": True},
        )
        body = response.json()
        assert body["action_plan"]["primary"]["phone"] == "1930"


def test_store_text_false_does_not_persist_text(monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")

    with TestClient(app) as client:
        response = client.post(
            "/v1/check",
            json={"text": "some sensitive message", "store_text": False},
        )
        case = _fetch_case(response.json()["case_id"])
        assert case is not None
        assert case.raw_text is None


def test_store_text_true_persists_text(monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")

    with TestClient(app) as client:
        response = client.post(
            "/v1/check",
            json={"text": "some sensitive message", "store_text": True},
        )
        case = _fetch_case(response.json()["case_id"])
        assert case is not None
        assert case.raw_text == "some sensitive message"
