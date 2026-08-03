"""Unit tests for core/llm_provider.py::check_model_availability -- the
startup check that catches a stale/misspelled MODEL_NAME once, loudly,
instead of every live request 404ing into signal="unknown" forever.
"""
from __future__ import annotations

import pytest

from core.llm_provider import check_model_availability


@pytest.mark.asyncio
async def test_available_when_prober_succeeds() -> None:
    async def prober(provider: str, model_name: str, api_key: str) -> None:
        return None

    available, reason = await check_model_availability("gemini", "gemini-flash-latest", "fake-key", prober=prober)
    assert available is True
    assert reason is None


@pytest.mark.asyncio
async def test_unavailable_when_prober_raises() -> None:
    async def prober(provider: str, model_name: str, api_key: str) -> None:
        raise RuntimeError("404 NOT_FOUND")

    available, reason = await check_model_availability("gemini", "gemini-1.5-flash", "fake-key", prober=prober)
    assert available is False
    assert reason is not None
    assert "gemini-1.5-flash" in reason
    assert "404 NOT_FOUND" in reason


@pytest.mark.asyncio
async def test_prober_receives_the_configured_provider_model_and_key() -> None:
    seen: dict = {}

    async def prober(provider: str, model_name: str, api_key: str) -> None:
        seen["provider"] = provider
        seen["model_name"] = model_name
        seen["api_key"] = api_key

    await check_model_availability("gemini", "gemini-flash-latest", "fake-key", prober=prober)
    assert seen == {"provider": "gemini", "model_name": "gemini-flash-latest", "api_key": "fake-key"}
