"""Endpoint round-trip against an in-memory SQLite test DB, the store_text
contract, and image-upload validation (size/type/availability rejection --
the full mocked-extractor success path is tested at the graph level in
tests/test_vision_e2e.py, since the API layer builds its graph from the real
default vision caller with no injection point to mock through TestClient).
"""
from __future__ import annotations

import asyncio
import uuid

from fastapi.testclient import TestClient

from api.main import app
from core.memory.models import Case
from core.vision import extract as vision_extract
from core.vision.extract import PNG_MAGIC
from domains.suraksha import register as register_module


def _fetch_case(case_id: str) -> Case | None:
    async def _get() -> Case | None:
        async with app.state.sessionmaker() as session:
            return await session.get(Case, uuid.UUID(case_id))

    return asyncio.run(_get())


def test_healthz_reports_degraded_without_pattern_agent(monkeypatch) -> None:
    # No MODEL_API_KEY set in this environment -> register.py skips the pattern
    # agent, so /healthz should honestly report rules-only, degraded status,
    # with a reason -- the live model check never even runs (nothing to check).
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.delenv("MODEL_API_KEY", raising=False)
    monkeypatch.delenv("SURAKSHA_OFFLINE", raising=False)
    with TestClient(app) as client:
        response = client.get("/healthz")
        assert response.status_code == 200
        assert response.json() == {
            "status": "degraded",
            "active_agents": ["rules"],
            "vision_available": False,
            "degraded_reason": "MODEL_API_KEY not set",
        }


async def _fake_check_available(provider: str, model_name: str, api_key: str):
    return True, None


async def _fake_check_unavailable(provider: str, model_name: str, api_key: str):
    return False, f"model {model_name!r} is not available: simulated 404"


def test_healthz_reports_ok_when_pattern_agent_configured(monkeypatch) -> None:
    # Constructing PatternAgent only reads the prompt file off disk and stores
    # env-var-driven config for later -- it never calls the model API on its
    # own. Startup now also runs a live model-availability check though (see
    # domains/suraksha/register.py::build_suraksha_graph), so that's faked out
    # here too to keep this test offline.
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.setenv("MODEL_API_KEY", "test-key-not-a-real-credential")
    monkeypatch.delenv("SURAKSHA_OFFLINE", raising=False)
    monkeypatch.setattr(register_module, "check_model_availability", _fake_check_available)
    with TestClient(app) as client:
        response = client.get("/healthz")
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "ok"
        assert set(body["active_agents"]) == {"rules", "pattern"}
        assert body["vision_available"] is True
        assert body["degraded_reason"] is None


def test_healthz_reports_degraded_reason_when_configured_model_unavailable(monkeypatch) -> None:
    # A key IS present, but the live check finds the configured MODEL_NAME
    # unreachable (e.g. retired/misspelled) -- this is the exact failure mode
    # this check exists to catch: without it, the pattern agent would register
    # successfully and then 404 on every request from here on.
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.setenv("MODEL_API_KEY", "test-key-not-a-real-credential")
    monkeypatch.delenv("SURAKSHA_OFFLINE", raising=False)
    monkeypatch.setattr(register_module, "check_model_availability", _fake_check_unavailable)
    with TestClient(app) as client:
        response = client.get("/healthz")
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "degraded"
        assert body["active_agents"] == ["rules"]
        assert body["vision_available"] is False
        assert "not available" in body["degraded_reason"]


def test_check_endpoint_returns_fused_verdict(monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.setenv("USER_HASH_SALT", "test-salt")

    with TestClient(app) as client:
        response = client.post(
            "/v1/check",
            data={"text": "Enter your UPI PIN to receive the refund of Rs 500"},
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
            data={"text": "irrelevant text", "money_already_lost": "true"},
        )
        body = response.json()
        assert body["action_plan"]["primary"]["phone"] == "1930"


def test_store_text_false_does_not_persist_text(monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")

    with TestClient(app) as client:
        response = client.post(
            "/v1/check",
            data={"text": "some sensitive message", "store_text": "false"},
        )
        case = _fetch_case(response.json()["case_id"])
        assert case is not None
        assert case.raw_text is None


def test_store_text_true_persists_text(monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")

    with TestClient(app) as client:
        response = client.post(
            "/v1/check",
            data={"text": "some sensitive message", "store_text": "true"},
        )
        case = _fetch_case(response.json()["case_id"])
        assert case is not None
        assert case.raw_text == "some sensitive message"


def test_missing_text_and_image_is_rejected(monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    with TestClient(app) as client:
        response = client.post("/v1/check", data={})
        assert response.status_code == 400


def test_image_upload_rejected_when_vision_unavailable(monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.delenv("MODEL_API_KEY", raising=False)
    monkeypatch.delenv("SURAKSHA_OFFLINE", raising=False)
    with TestClient(app) as client:
        response = client.post(
            "/v1/check",
            files={"image": ("a.png", PNG_MAGIC + b"0" * 20, "image/png")},
        )
        assert response.status_code == 400
        assert "not available" in response.json()["detail"]


def test_oversize_image_rejected(monkeypatch) -> None:
    # Monkeypatch the limit down rather than uploading a genuinely large (5MB+)
    # body -- multipart uploads that size are dramatically slower to spool in
    # this sandbox (real time dominated by blocked I/O, not CPU: confirmed by
    # hand, a 5MB+1 upload took over a minute wall-clock for ~0.5s of actual
    # work). A tiny payload against a tiny limit exercises the identical
    # validate_image() code path.
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.setenv("MODEL_API_KEY", "test-key-not-a-real-credential")
    monkeypatch.setattr(vision_extract, "_MAX_IMAGE_BYTES", 10)
    monkeypatch.setattr(register_module, "check_model_availability", _fake_check_available)
    with TestClient(app) as client:
        oversized = PNG_MAGIC + b"0" * 20
        response = client.post(
            "/v1/check",
            files={"image": ("big.png", oversized, "image/png")},
        )
        assert response.status_code == 400
        assert "larger than" in response.json()["detail"]


def test_wrong_type_image_rejected(monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.setenv("MODEL_API_KEY", "test-key-not-a-real-credential")
    monkeypatch.setattr(register_module, "check_model_availability", _fake_check_available)
    with TestClient(app) as client:
        response = client.post(
            "/v1/check",
            files={"image": ("a.gif", b"GIF89a" + b"0" * 20, "image/gif")},
        )
        assert response.status_code == 400
        assert "unsupported image type" in response.json()["detail"]
