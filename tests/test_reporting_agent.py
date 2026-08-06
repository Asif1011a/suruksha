"""Unit tests for domains/suraksha/agents/reporting_agent.py::route -- the
decision table from verdict/money_already_lost to an OFFICIAL_CHANNELS entry.

These exercise route() directly (not through the full graph/API) so the
verdict level can be varied explicitly, including combinations the existing
end-to-end tests never happened to hit.
"""
from __future__ import annotations

import pytest
from conftest import make_case_state

from domains.suraksha.agents.reporting_agent import route


@pytest.mark.parametrize(
    "verdict",
    [
        None,
        {"level": "SAFE", "score": 1.0, "driver": "fusion"},
        {"level": "CAUTION", "score": 0.4, "driver": "fusion"},
        {"level": "SCAM", "score": 1.0, "driver": "critical_override"},
    ],
    ids=["no_verdict_yet", "SAFE", "CAUTION", "SCAM"],
)
def test_money_already_lost_routes_to_financial_loss_regardless_of_verdict(verdict) -> None:
    state = make_case_state("irrelevant text", money_already_lost=True, verdict=verdict)
    result = route(state)
    assert result["primary"]["name"] == "National Cybercrime Helpline"
    assert result["primary"]["phone"] == "1930"
    assert result["secondary"]["name"] == "Chakshu (Sanchar Saathi)"


@pytest.mark.parametrize(
    "verdict,expected_primary_name",
    [
        ({"level": "SCAM", "score": 1.0, "driver": "critical_override"}, "Chakshu (Sanchar Saathi)"),
        ({"level": "CAUTION", "score": 0.4, "driver": "fusion"}, "Chakshu (Sanchar Saathi)"),
        ({"level": "SAFE", "score": 1.0, "driver": "fusion"}, None),
    ],
    ids=["SCAM", "CAUTION", "SAFE"],
)
def test_verdict_routing_when_money_not_lost(verdict, expected_primary_name) -> None:
    state = make_case_state("irrelevant text", money_already_lost=False, verdict=verdict)
    result = route(state)
    if expected_primary_name is None:
        assert result["primary"] is None
    else:
        assert result["primary"]["name"] == expected_primary_name
