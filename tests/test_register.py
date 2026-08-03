"""Unit tests for domains/suraksha/register.py::select_agents -- the
unavailable-at-startup path. The failed-at-runtime path (an agent that IS
registered but errors on a specific call) is unchanged and covered by
tests/test_graph.py::test_graph_agent_timeout_yields_unknown_and_caution_floor.

build_suraksha_graph()'s live model-availability check (a third path: a key
IS present but the configured MODEL_NAME itself isn't reachable) is covered
further down, with check_model_availability replaced by a fake so these stay
fast and offline like everything else here.
"""
from __future__ import annotations

import pytest

from domains.suraksha import register as register_module
from domains.suraksha.register import select_agents


def test_pattern_agent_registered_when_api_key_set(monkeypatch) -> None:
    monkeypatch.setenv("MODEL_API_KEY", "test-key-not-a-real-credential")
    monkeypatch.delenv("SURAKSHA_OFFLINE", raising=False)

    agents = select_agents()

    assert {a.name for a in agents} == {"rules", "pattern"}


def test_pattern_agent_skipped_without_api_key(monkeypatch) -> None:
    monkeypatch.delenv("MODEL_API_KEY", raising=False)
    monkeypatch.delenv("SURAKSHA_OFFLINE", raising=False)

    agents = select_agents()

    assert [a.name for a in agents] == ["rules"]


def test_pattern_agent_skipped_when_offline_even_with_api_key(monkeypatch) -> None:
    # SURAKSHA_OFFLINE=1 overrides a present key -- an explicit opt-out, not
    # just a missing-credential fallback.
    monkeypatch.setenv("MODEL_API_KEY", "test-key-not-a-real-credential")
    monkeypatch.setenv("SURAKSHA_OFFLINE", "1")

    agents = select_agents()

    assert [a.name for a in agents] == ["rules"]


def test_missing_api_key_logs_loudly(monkeypatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.delenv("MODEL_API_KEY", raising=False)
    monkeypatch.delenv("SURAKSHA_OFFLINE", raising=False)

    with caplog.at_level("WARNING"):
        select_agents()

    assert "MODEL_API_KEY not set" in caplog.text
    assert "active agents = ['rules']" in caplog.text


def test_offline_flag_logs_loudly(monkeypatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setenv("MODEL_API_KEY", "test-key-not-a-real-credential")
    monkeypatch.setenv("SURAKSHA_OFFLINE", "1")

    with caplog.at_level("WARNING"):
        select_agents()

    assert "SURAKSHA_OFFLINE=1" in caplog.text


async def _fake_check_available(provider: str, model_name: str, api_key: str):
    return True, None


async def _fake_check_unavailable(provider: str, model_name: str, api_key: str):
    return False, f"model {model_name!r} is not available: simulated 404"


@pytest.mark.asyncio
async def test_build_suraksha_graph_healthy_when_key_and_model_both_available(monkeypatch) -> None:
    monkeypatch.setenv("MODEL_API_KEY", "test-key-not-a-real-credential")
    monkeypatch.delenv("SURAKSHA_OFFLINE", raising=False)
    monkeypatch.setattr(register_module, "check_model_availability", _fake_check_available)

    wiring = await register_module.build_suraksha_graph()

    assert set(wiring.active_agents) == {"rules", "pattern"}
    assert wiring.vision_available is True
    assert wiring.degraded_reason is None


@pytest.mark.asyncio
async def test_build_suraksha_graph_degrades_when_configured_model_unavailable(
    monkeypatch, caplog: pytest.LogCaptureFixture
) -> None:
    # A key IS present (unlike test_pattern_agent_skipped_without_api_key) --
    # this is the new failure mode: the live check finds the specific
    # MODEL_NAME unreachable (stale/misspelled/retired), so the pattern agent
    # that select_agents() already added gets pulled back out, loudly, rather
    # than shipping to register with a model that will 404 on every request.
    monkeypatch.setenv("MODEL_API_KEY", "test-key-not-a-real-credential")
    monkeypatch.delenv("SURAKSHA_OFFLINE", raising=False)
    monkeypatch.setattr(register_module, "check_model_availability", _fake_check_unavailable)

    with caplog.at_level("WARNING"):
        wiring = await register_module.build_suraksha_graph()

    assert wiring.active_agents == ["rules"]
    assert wiring.vision_available is False
    assert wiring.degraded_reason is not None
    assert "not available" in wiring.degraded_reason
    assert "simulated 404" in caplog.text


@pytest.mark.asyncio
async def test_build_suraksha_graph_degraded_reason_when_no_key(monkeypatch) -> None:
    # No key at all -- the live check never runs (nothing to check), and the
    # reason mirrors select_agents()'s own no-key reasoning.
    monkeypatch.delenv("MODEL_API_KEY", raising=False)
    monkeypatch.delenv("SURAKSHA_OFFLINE", raising=False)

    wiring = await register_module.build_suraksha_graph()

    assert wiring.active_agents == ["rules"]
    assert wiring.degraded_reason == "MODEL_API_KEY not set"
