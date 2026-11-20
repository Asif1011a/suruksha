"""Mocked-LLM tests for domains/suraksha/agents/pattern_agent.py: every failure
path must degrade to signal="unknown" and never raise, PII must never reach the
injected model_caller, invented reason codes must be dropped (not fail the whole
response), and repeat calls on the same text must hit the in-process cache.

The one real-API test is marked @pytest.mark.live and excluded by pyproject.toml's
`addopts = "-m 'not live'"`, so a plain `pytest` run never needs network access or
MODEL_API_KEY.
"""
from __future__ import annotations

import json
import os

import pytest
from conftest import make_case_state

from domains.suraksha.agents import pattern_agent as pattern_agent_module
from domains.suraksha.agents.pattern_agent import PatternAgent


def _json_caller(payload: dict):
    async def caller(system_prompt: str, text: str) -> str:
        return json.dumps(payload)

    return caller


@pytest.mark.asyncio
async def test_valid_response_produces_finding() -> None:
    caller = _json_caller({"signal": "malicious", "confidence": 0.9, "reason_codes": ["P001_URGENCY_PRESSURE"]})
    agent = PatternAgent(model_caller=caller)

    finding = await agent.run(make_case_state("Act now or your account will be blocked in 1 hour!"))

    assert finding.agent == "pattern"
    assert finding.signal == "malicious"
    assert finding.confidence == 0.9
    assert finding.error is None
    assert [r.code for r in finding.reasons] == ["P001_URGENCY_PRESSURE"]


@pytest.mark.asyncio
async def test_malformed_json_yields_unknown() -> None:
    async def caller(system_prompt: str, text: str) -> str:
        return "not json at all"

    agent = PatternAgent(model_caller=caller)
    finding = await agent.run(make_case_state("anything"))

    assert finding.signal == "unknown"
    assert finding.confidence == 0.0
    assert finding.error is not None
    assert "malformed JSON" in finding.error


@pytest.mark.asyncio
async def test_invented_reason_code_is_dropped_not_fatal(caplog: pytest.LogCaptureFixture) -> None:
    caller = _json_caller(
        {
            "signal": "suspicious",
            "confidence": 0.6,
            "reason_codes": ["P001_URGENCY_PRESSURE", "P999_MADE_UP_BY_THE_MODEL"],
        }
    )
    agent = PatternAgent(model_caller=caller)

    with caplog.at_level("WARNING"):
        finding = await agent.run(make_case_state("anything"))

    assert finding.signal == "suspicious"
    assert finding.error is None
    assert [r.code for r in finding.reasons] == ["P001_URGENCY_PRESSURE"]
    assert "P999_MADE_UP_BY_THE_MODEL" in caplog.text


@pytest.mark.asyncio
async def test_out_of_range_confidence_yields_unknown() -> None:
    caller = _json_caller({"signal": "malicious", "confidence": 1.5, "reason_codes": []})
    agent = PatternAgent(model_caller=caller)
    finding = await agent.run(make_case_state("anything"))

    assert finding.signal == "unknown"
    assert finding.error is not None
    assert "confidence" in finding.error


@pytest.mark.asyncio
async def test_invalid_signal_yields_unknown() -> None:
    caller = _json_caller({"signal": "definitely_a_scam", "confidence": 0.9, "reason_codes": []})
    agent = PatternAgent(model_caller=caller)
    finding = await agent.run(make_case_state("anything"))

    assert finding.signal == "unknown"
    assert finding.error is not None
    assert "invalid signal" in finding.error


@pytest.mark.asyncio
async def test_api_error_yields_unknown() -> None:
    async def caller(system_prompt: str, text: str) -> str:
        raise RuntimeError("500 Internal Server Error")

    agent = PatternAgent(model_caller=caller)
    finding = await agent.run(make_case_state("anything"))

    assert finding.signal == "unknown"
    assert finding.error is not None
    assert "500 Internal Server Error" in finding.error


@pytest.mark.asyncio
async def test_timeout_yields_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pattern_agent_module, "_MODEL_TIMEOUT_SECONDS", 0.05)

    async def caller(system_prompt: str, text: str) -> str:
        import asyncio

        await asyncio.sleep(0.3)
        return json.dumps({"signal": "benign", "confidence": 0.1, "reason_codes": []})

    agent = PatternAgent(model_caller=caller)
    finding = await agent.run(make_case_state("anything"))

    assert finding.signal == "unknown"
    assert finding.error is not None
    assert "Timeout" in finding.error or "timeout" in finding.error


@pytest.mark.asyncio
async def test_phone_number_never_reaches_model_caller() -> None:
    received: dict[str, str] = {}

    async def caller(system_prompt: str, text: str) -> str:
        received["text"] = text
        return json.dumps({"signal": "benign", "confidence": 0.1, "reason_codes": []})

    agent = PatternAgent(model_caller=caller)
    await agent.run(make_case_state("Call me on 9876543210 to claim your refund"))

    assert "9876543210" not in received["text"]
    assert "[REDACTED_PHONE]" in received["text"]


@pytest.mark.asyncio
async def test_repeat_call_hits_cache_not_model() -> None:
    call_count = 0

    async def caller(system_prompt: str, text: str) -> str:
        nonlocal call_count
        call_count += 1
        return json.dumps({"signal": "malicious", "confidence": 0.9, "reason_codes": []})

    agent = PatternAgent(model_caller=caller)
    text = "Enter your UPI PIN to receive the refund of Rs 500"

    first = await agent.run(make_case_state(text))
    second = await agent.run(make_case_state("  ENTER your upi pin to RECEIVE the refund of Rs 500  "))

    assert call_count == 1
    assert first.signal == second.signal == "malicious"


@pytest.mark.live
@pytest.mark.asyncio
async def test_live_pattern_agent_smoke() -> None:
    if not os.environ.get("MODEL_API_KEY"):
        pytest.skip("MODEL_API_KEY not set")

    agent = PatternAgent()
    finding = await agent.run(make_case_state("Enter your UPI PIN to receive the refund of Rs 500"))

    assert finding.signal in {"benign", "suspicious", "malicious", "unknown"}
    if finding.signal == "unknown":
        pytest.fail(f"live call failed: {finding.error}")


# --- M7: the detected language reaches the prompt, and keys the cache ------------------------------

_OK = {"signal": "suspicious", "confidence": 0.7, "reason_codes": []}


def _spy(seen: list):
    async def caller(system_prompt: str, text: str) -> str:
        seen.append(system_prompt)
        return json.dumps(_OK)

    return caller


@pytest.mark.asyncio
@pytest.mark.parametrize(("language", "needle"), [("ta", "Tamil"), ("hi", "Hindi"), ("mixed", "code-mixed")])
async def test_indian_language_is_named_in_the_system_prompt(language: str, needle: str) -> None:
    seen: list[str] = []
    state = make_case_state("some message")
    state["language"] = language
    await PatternAgent(model_caller=_spy(seen)).run(state)
    assert needle in seen[0]
    assert f"`{language}`" in seen[0]
    # The output contract and closed code list are untouched by the addendum.
    assert "Closed reason code list" in seen[0] and "strict JSON only" in seen[0]


@pytest.mark.asyncio
async def test_english_prompt_has_no_language_addendum() -> None:
    seen: list[str] = []
    await PatternAgent(model_caller=_spy(seen)).run(make_case_state("some message"))
    assert "This message's language" not in seen[0]


@pytest.mark.asyncio
async def test_the_same_text_in_two_languages_is_not_a_cache_hit() -> None:
    seen: list[str] = []
    agent = PatternAgent(model_caller=_spy(seen))
    en, ta = make_case_state("identical words"), make_case_state("identical words")
    ta["language"] = "ta"
    await agent.run(en)
    await agent.run(ta)
    await agent.run(en)  # same language again: now it IS a hit
    assert len(seen) == 2
