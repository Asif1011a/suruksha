"""Unit tests for domains/suraksha/register.py::select_agents -- the
unavailable-at-startup path. The failed-at-runtime path (an agent that IS
registered but errors on a specific call) is unchanged and covered by
tests/test_graph.py::test_graph_agent_timeout_yields_unknown_and_caution_floor.
"""
from __future__ import annotations

import pytest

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
