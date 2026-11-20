"""domains/suraksha/agents/verification_agent.py: failure paths, grounding,
evidence, the not-applicable carve-out, caching. Mocked embedder and model
caller; a real in-memory SQLite corpus. No key, no network.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from conftest import hash_embedder, hash_vector, make_case_state, make_test_sessionmaker

from core.agents.base import NOT_APPLICABLE_PREFIX, is_failed, is_not_applicable
from core.rag.ingest import ingest_directory
from domains.suraksha.agents import verification_agent as va
from domains.suraksha.agents.verification_agent import VerificationAgent

PIN_URL = "https://example.org/pin-guidance"
SCAM = "Enter your UPI PIN to receive the refund of Rs 500 into your account"


async def _corpus(tmp_path: Path):  # type: ignore[no-untyped-def]
    (tmp_path / "pin.md").write_text(
        f"---\nsource: PIN guidance\nurl: {PIN_URL}\n---\nA UPI PIN is never needed to receive money or a refund.",
        encoding="utf-8",
    )
    (tmp_path / "arrest.md").write_text(
        "---\nsource: Arrest guidance\n---\nPolice never arrest anyone over a phone call or demand a settlement fine.",
        encoding="utf-8",
    )
    sm = await make_test_sessionmaker()
    await ingest_directory(tmp_path, sm, hash_embedder)
    return sm


def _caller(payload: object, seen: list | None = None):  # type: ignore[no-untyped-def]
    async def call(system_prompt: str, text: str) -> str:
        if seen is not None:
            seen.append((system_prompt, text))
        return payload if isinstance(payload, str) else json.dumps(payload)

    return call


def _agent(sm, caller, **kw) -> VerificationAgent:  # type: ignore[no-untyped-def]
    return VerificationAgent(sm, embedder=hash_embedder, model_caller=caller, min_score=0.3, **kw)


async def _run(agent: VerificationAgent, text: str = SCAM, language: str = "en"):  # type: ignore[no-untyped-def]
    state = make_case_state(text)
    state["language"] = language
    return await agent.run(state)


# --- grounded findings, evidence -------------------------------------------------


@pytest.mark.asyncio
async def test_grounded_malicious_finding_cites_the_chunks_the_model_named(tmp_path: Path) -> None:
    sm = await _corpus(tmp_path)
    agent = _agent(
        sm,
        _caller({"signal": "malicious", "confidence": 0.9, "reason_codes": ["V010_CONTRADICTS_OFFICIAL_GUIDANCE"], "evidence_ids": [1]}),
    )
    finding = await _run(agent)

    assert (finding.agent, finding.signal, finding.confidence, finding.error) == ("verification", "malicious", 0.9, None)
    assert [r.code for r in finding.reasons] == ["V010_CONTRADICTS_OFFICIAL_GUIDANCE"]
    assert finding.reasons[0].message_key == "verification.contradicts_guidance"
    assert len(finding.evidence) == 1
    ev = finding.evidence[0]
    assert ev.source == "PIN guidance" and ev.url == PIN_URL and ev.citable is True
    assert ev.excerpt and "UPI PIN" in ev.excerpt


@pytest.mark.asyncio
async def test_evidence_is_never_empty_when_a_signal_is_returned(tmp_path: Path) -> None:
    # The model names no valid excerpt (out-of-range / wrong types): every
    # retrieved chunk was in its context, so those are what get cited.
    sm = await _corpus(tmp_path)
    agent = _agent(sm, _caller({"signal": "suspicious", "confidence": 0.6, "reason_codes": [], "evidence_ids": [99, "x", True]}))
    finding = await _run(agent)
    assert finding.signal == "suspicious"
    assert finding.evidence and all(e.citable and e.source for e in finding.evidence)


@pytest.mark.asyncio
async def test_the_model_never_supplies_a_url_the_evidence_comes_from_the_corpus(tmp_path: Path) -> None:
    sm = await _corpus(tmp_path)
    agent = _agent(
        sm,
        _caller({"signal": "malicious", "confidence": 0.9, "reason_codes": [], "evidence_ids": [1], "url": "https://evil.example"}),
    )
    finding = await _run(agent)
    assert all(e.url in (PIN_URL, None) for e in finding.evidence)


@pytest.mark.asyncio
async def test_prompt_contains_the_message_and_numbered_excerpts(tmp_path: Path) -> None:
    sm = await _corpus(tmp_path)
    seen: list = []
    agent = _agent(sm, _caller({"signal": "benign", "confidence": 0.5, "reason_codes": [], "evidence_ids": [1]}, seen))
    await _run(agent)
    _, user_content = seen[0]
    assert "MESSAGE:" in user_content and "GUIDANCE EXCERPTS:" in user_content
    assert "[1] (PIN guidance)" in user_content


@pytest.mark.asyncio
async def test_foreign_and_invented_reason_codes_are_dropped(tmp_path: Path, caplog) -> None:
    sm = await _corpus(tmp_path)
    agent = _agent(
        sm,
        _caller(
            {
                "signal": "suspicious",
                "confidence": 0.7,
                "reason_codes": ["V010_CONTRADICTS_OFFICIAL_GUIDANCE", "P001_URGENCY_PRESSURE", "V999_MADE_UP"],
                "evidence_ids": [1],
            }
        ),
    )
    with caplog.at_level("WARNING"):
        finding = await _run(agent)
    assert [r.code for r in finding.reasons] == ["V010_CONTRADICTS_OFFICIAL_GUIDANCE"]
    assert "dropped" in caplog.text


@pytest.mark.asyncio
async def test_pii_is_redacted_before_it_reaches_the_embedder_or_the_model(tmp_path: Path) -> None:
    sm = await _corpus(tmp_path)
    seen: list = []
    embedded: list[str] = []

    async def spy_embedder(texts: list[str], task_type: str) -> list[list[float]]:
        embedded.extend(texts)
        return [hash_vector(t) for t in texts]

    agent = VerificationAgent(
        sm, embedder=spy_embedder, min_score=0.0,
        model_caller=_caller({"signal": "benign", "confidence": 0.5, "reason_codes": [], "evidence_ids": [1]}, seen),
    )
    await _run(agent, "Call me on 9876543210 and enter your UPI PIN to receive the refund")
    assert all("9876543210" not in t for t in embedded)
    assert "9876543210" not in seen[0][1]


# --- not applicable is not a failure ----------------------------------------------


@pytest.mark.asyncio
async def test_empty_corpus_is_not_applicable_not_a_failure() -> None:
    sm = await make_test_sessionmaker()  # nothing ingested
    finding = await _run(_agent(sm, _caller({"signal": "benign", "confidence": 1, "reason_codes": [], "evidence_ids": []})))
    assert finding.signal == "unknown"
    assert finding.error == f"{NOT_APPLICABLE_PREFIX}no_grounding"
    assert is_not_applicable(finding) and not is_failed(finding)


@pytest.mark.asyncio
async def test_nothing_above_the_relevance_floor_is_not_applicable_and_the_model_is_never_called(tmp_path: Path) -> None:
    sm = await _corpus(tmp_path)
    called: list = []
    agent = VerificationAgent(
        sm, embedder=hash_embedder, min_score=0.5,
        model_caller=_caller({"signal": "benign", "confidence": 1, "reason_codes": [], "evidence_ids": []}, called),
    )
    finding = await _run(agent, "Your parcel will be delivered tomorrow between nine and five")
    assert finding.error == f"{NOT_APPLICABLE_PREFIX}no_grounding"
    assert called == []  # an ungrounded answer is worse than none: don't even ask


@pytest.mark.asyncio
async def test_model_saying_not_addressed_is_not_applicable(tmp_path: Path) -> None:
    sm = await _corpus(tmp_path)
    agent = _agent(sm, _caller({"signal": "not_addressed", "confidence": 0.0, "reason_codes": [], "evidence_ids": []}))
    finding = await _run(agent)
    assert finding.error == f"{NOT_APPLICABLE_PREFIX}claim_not_addressed"
    assert finding.evidence == []


@pytest.mark.asyncio
async def test_empty_message_is_not_applicable() -> None:
    sm = await make_test_sessionmaker()
    finding = await _run(_agent(sm, _caller({})), "   ")
    assert finding.error == f"{NOT_APPLICABLE_PREFIX}no_text"


# --- real failures stay failures (they floor at CAUTION via the aggregator) ----------


async def _failed_with(sm, caller, text: str = SCAM):  # type: ignore[no-untyped-def]
    finding = await _run(_agent(sm, caller), text)
    assert finding.signal == "unknown" and is_failed(finding) and not is_not_applicable(finding)
    return finding


@pytest.mark.asyncio
async def test_malformed_json_is_a_failure(tmp_path: Path) -> None:
    f = await _failed_with(await _corpus(tmp_path), _caller("not json at all"))
    assert "malformed JSON" in (f.error or "")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("payload", "needle"),
    [
        ({"signal": "maybe", "confidence": 0.5, "reason_codes": []}, "invalid signal"),
        ({"signal": "benign", "confidence": 7, "reason_codes": []}, "confidence"),
        ({"signal": "benign", "confidence": True, "reason_codes": []}, "confidence"),
        ({"signal": "benign", "confidence": 0.5, "reason_codes": "V010"}, "reason_codes"),
        ([1, 2, 3], "not a JSON object"),
    ],
)
async def test_invalid_model_output_is_a_failure(tmp_path: Path, payload: object, needle: str) -> None:
    f = await _failed_with(await _corpus(tmp_path), _caller(payload))
    assert needle in (f.error or "")


@pytest.mark.asyncio
async def test_model_error_is_a_failure_not_an_exception(tmp_path: Path) -> None:
    async def boom(system_prompt: str, text: str) -> str:
        raise RuntimeError("503 UNAVAILABLE")

    f = await _failed_with(await _corpus(tmp_path), boom)
    assert "RuntimeError: 503 UNAVAILABLE" in (f.error or "")


@pytest.mark.asyncio
async def test_embedder_error_is_a_failure_not_an_exception(tmp_path: Path) -> None:
    sm = await _corpus(tmp_path)

    async def boom(texts: list[str], task_type: str) -> list[list[float]]:
        raise RuntimeError("embedding quota exhausted")

    agent = VerificationAgent(sm, embedder=boom, model_caller=_caller({}), min_score=0.0)
    finding = await _run(agent)
    assert finding.signal == "unknown" and is_failed(finding)
    assert "embedding quota exhausted" in (finding.error or "")


@pytest.mark.asyncio
async def test_timeout_is_a_failure_with_the_agents_own_error(tmp_path: Path, monkeypatch) -> None:
    sm = await _corpus(tmp_path)
    monkeypatch.setattr(va, "_TOTAL_TIMEOUT_SECONDS", 0.05)

    async def slow(system_prompt: str, text: str) -> str:
        await asyncio.sleep(1)
        return "{}"

    finding = await _run(_agent(sm, slow))
    assert finding.signal == "unknown" and is_failed(finding)
    assert "TimeoutError" in (finding.error or "")


def test_internal_timeout_stays_below_the_graph_wrapper() -> None:
    # Otherwise the graph's generic wrapper would always win the race and this
    # agent's own, more specific timeout error would never be produced.
    from core.orchestrator.graph import _AGENT_TIMEOUT_SECONDS

    assert va._TOTAL_TIMEOUT_SECONDS < _AGENT_TIMEOUT_SECONDS


# --- language, caching ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_detected_indian_language_is_passed_to_the_prompt_english_is_not(tmp_path: Path) -> None:
    sm = await _corpus(tmp_path)
    seen: list = []
    agent = _agent(sm, _caller({"signal": "benign", "confidence": 0.5, "reason_codes": [], "evidence_ids": [1]}, seen))
    await _run(agent, SCAM, language="ta")
    await _run(agent, SCAM + " again please", language="en")
    assert "detected language code `ta`" in seen[0][0]
    assert "detected language" not in seen[1][0]


@pytest.mark.asyncio
async def test_a_real_signal_is_cached_but_not_applicable_and_failures_are_not(tmp_path: Path) -> None:
    sm = await _corpus(tmp_path)
    calls: list = []
    agent = _agent(sm, _caller({"signal": "suspicious", "confidence": 0.6, "reason_codes": [], "evidence_ids": [1]}, calls))
    first = await _run(agent)
    second = await _run(agent)
    assert len(calls) == 1 and second.signal == first.signal and second.evidence == first.evidence

    # Not-applicable depends on corpus state (it can be populated later): never cached.
    empty = await make_test_sessionmaker()
    na_calls: list = []
    na_agent = _agent(empty, _caller({}, na_calls))
    await _run(na_agent)
    await _run(na_agent)
    assert na_calls == []  # (model was never reached) -- and a second run re-checks the corpus:
    from core.memory.models import CorpusChunk

    async with empty() as session:
        session.add(CorpusChunk(source="late", url=None, text="upi pin refund", embedding=hash_vector("upi pin refund")))
        await session.commit()
    na_agent._model_caller = _caller({"signal": "benign", "confidence": 0.5, "reason_codes": [], "evidence_ids": [1]})
    late = await _run(na_agent)
    assert late.signal == "benign"  # picked up the newly populated corpus
