"""End-to-end tests for the vision -> normalize -> text-agent pipeline, using a
mocked vision extractor (and, for the redaction test, a mocked pattern agent
too) -- no real image bytes or network calls needed, mirroring the pattern
already established in tests/test_graph.py for text-only cases.
"""
from __future__ import annotations

import json

import pytest

from core.agents.base import Reason
from core.orchestrator.graph import DomainConfig, build_graph
from core.orchestrator.state import CaseState
from domains.suraksha.agents.pattern_agent import PatternAgent
from domains.suraksha.agents.reporting_agent import route
from domains.suraksha.agents.rules_agent import RulesAgent
from domains.suraksha.constants import (
    EVIDENCE_CHECKLIST,
    OFFICIAL_CHANNELS,
    STATIC_FALLBACK_RESPONSE,
)

_TRANSLATIONS = {
    "en": {
        "verdict.scam": "This looks like a scam.",
        "verdict.caution": "Some red flags were found.",
        "verdict.safe": "No red flags found.",
        "rule.pin_to_receive": "PIN sharing red flag.",
        "vision.image_unreadable": "We couldn't read the image.",
    }
}

# JPEG magic bytes so validate_image() accepts it -- the actual content is never
# read, since extraction is always mocked in these tests.
_FAKE_IMAGE = b"\xff\xd8\xff" + b"0" * 20


def _config() -> DomainConfig:
    def router(state: CaseState) -> dict:
        return {"primary": None, "secondary": None, "checklist": EVIDENCE_CHECKLIST}

    return DomainConfig(
        router=router,
        translations=_TRANSLATIONS,
        official_channels=OFFICIAL_CHANNELS,
        static_fallback=STATIC_FALLBACK_RESPONSE,
        vision_system_prompt="extract the message",
        vision_unreadable_reason=Reason(code="V001_IMAGE_UNREADABLE", message_key="vision.image_unreadable"),
    )


def _image_state(money_already_lost: bool = False) -> dict:
    return {
        "raw_input": {
            "kind": "image",
            "text": None,
            "image_ref": None,
            "image_bytes": _FAKE_IMAGE,
            "image_mime_type": "image/jpeg",
        },
        "money_already_lost": money_already_lost,
    }


@pytest.mark.asyncio
async def test_image_to_scam_verdict_with_mocked_extractor() -> None:
    async def mock_vision_caller(system_prompt: str, image_bytes: bytes, mime_type: str) -> str:
        return json.dumps({"extracted_text": "Enter your UPI PIN to receive the refund of Rs 500", "entities": {}})

    graph = build_graph([RulesAgent()], _config(), vision_caller=mock_vision_caller)
    result = await graph.ainvoke(_image_state())

    response = result["response"]
    assert response["verdict"]["level"] == "SCAM"
    assert any(r["code"] == "R001_PIN_TO_RECEIVE" for r in response["reasons"])
    # Vision succeeded -- no synthetic "vision" finding, so it's not in checks_run.
    assert response["checks_run"] == ["rules"]
    # Image bytes must not linger in the final state past normalize_node.
    assert result["raw_input"]["image_bytes"] is None


@pytest.mark.asyncio
async def test_image_extraction_failure_floors_at_caution_with_distinct_reason() -> None:
    async def failing_vision_caller(system_prompt: str, image_bytes: bytes, mime_type: str) -> str:
        return "not json"

    graph = build_graph([RulesAgent()], _config(), vision_caller=failing_vision_caller)
    result = await graph.ainvoke(_image_state())

    response = result["response"]
    assert response["verdict"]["level"] == "CAUTION"
    assert any(r["code"] == "V001_IMAGE_UNREADABLE" for r in response["reasons"])
    # The extraction FAILED, so no screenshot reading was done: it is not a check that ran.
    assert "vision" not in response["checks_run"]


@pytest.mark.asyncio
async def test_vision_unavailable_floors_at_caution_without_calling_extractor() -> None:
    called = False

    async def should_not_be_called(system_prompt: str, image_bytes: bytes, mime_type: str) -> str:
        nonlocal called
        called = True
        return json.dumps({"extracted_text": "irrelevant", "entities": {}})

    config = _config()
    config.vision_system_prompt = None  # simulates no MODEL_API_KEY / SURAKSHA_OFFLINE=1

    graph = build_graph([RulesAgent()], config, vision_caller=should_not_be_called)
    result = await graph.ainvoke(_image_state())

    assert called is False
    response = result["response"]
    assert response["verdict"]["level"] == "CAUTION"
    assert any(r["code"] == "V001_IMAGE_UNREADABLE" for r in response["reasons"])


@pytest.mark.asyncio
async def test_phone_number_extracted_from_image_is_redacted_before_pattern_agent() -> None:
    async def mock_vision_caller(system_prompt: str, image_bytes: bytes, mime_type: str) -> str:
        return json.dumps({"extracted_text": "Call 9876543210 to claim your refund", "entities": {}})

    received: dict[str, str] = {}

    async def recording_pattern_caller(system_prompt: str, text: str) -> str:
        received["text"] = text
        return json.dumps({"signal": "benign", "confidence": 0.1, "reason_codes": []})

    agents = [RulesAgent(), PatternAgent(model_caller=recording_pattern_caller)]
    graph = build_graph(agents, _config(), vision_caller=mock_vision_caller)
    await graph.ainvoke(_image_state())

    assert "9876543210" not in received["text"]
    assert "[REDACTED_PHONE]" in received["text"]


@pytest.mark.asyncio
async def test_image_money_already_lost_routes_independent_of_extraction() -> None:
    # Uses the real reporting_agent.route() (not the stub in _config()) so this
    # actually exercises the money_already_lost -> financial_loss channel logic,
    # not just a stub that returns the same thing regardless of state.
    async def mock_vision_caller(system_prompt: str, image_bytes: bytes, mime_type: str) -> str:
        return json.dumps({"extracted_text": "some ordinary message unrelated to money", "entities": {}})

    config = _config()
    config.router = route
    graph = build_graph([RulesAgent()], config, vision_caller=mock_vision_caller)
    result = await graph.ainvoke(_image_state(money_already_lost=True))

    assert result["response"]["action_plan"]["primary"]["phone"] == "1930"
