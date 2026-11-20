"""The verification agent wired into the graph and the registration logic:
citations reach the response only through the corpus-URL allowlist, checks_run
tells the truth, and the agent is registered only when it can actually work.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import hash_embedder, make_test_sessionmaker

from core.orchestrator.graph import build_graph
from core.rag.ingest import ingest_directory
from core.rag.retrieve import corpus_urls
from domains.suraksha import register as register_module
from domains.suraksha.agents.pattern_agent import PatternAgent
from domains.suraksha.agents.rules_agent import RulesAgent
from domains.suraksha.agents.verification_agent import VerificationAgent
from domains.suraksha.register import build_domain_config, build_suraksha_graph

GUIDANCE_URL = "https://example.org/pin-guidance"
SCAM = "Enter your UPI PIN to receive the refund of Rs 500 into your account"
INPUT = {"raw_input": {"kind": "text", "text": SCAM, "image_ref": None}, "money_already_lost": False}


def _json_caller(payload: dict):  # type: ignore[no-untyped-def]
    async def call(system_prompt: str, text: str) -> str:
        return json.dumps(payload)

    return call


async def _corpus(tmp_path: Path, url: str | None = GUIDANCE_URL):  # type: ignore[no-untyped-def]
    head = f"---\nsource: PIN guidance\n{f'url: {url}' if url else ''}\n---\n"
    (tmp_path / "pin.md").write_text(head + "A UPI PIN is never needed to receive money or a refund.", encoding="utf-8")
    sm = await make_test_sessionmaker()
    await ingest_directory(tmp_path, sm, hash_embedder)
    return sm


def _graph(sm, verification_payload: dict):  # type: ignore[no-untyped-def]
    agents = [
        RulesAgent(),
        PatternAgent(model_caller=_json_caller({"signal": "suspicious", "confidence": 0.6, "reason_codes": []})),
        VerificationAgent(sm, embedder=hash_embedder, model_caller=_json_caller(verification_payload), min_score=0.2),
    ]
    return build_graph(agents, build_domain_config(True, sm))


@pytest.mark.asyncio
async def test_citations_reach_the_response_with_their_url_when_it_is_in_the_corpus(tmp_path: Path) -> None:
    sm = await _corpus(tmp_path)
    graph = _graph(sm, {"signal": "malicious", "confidence": 0.9, "reason_codes": ["V010_CONTRADICTS_OFFICIAL_GUIDANCE"], "evidence_ids": [1]})
    response = (await graph.ainvoke(INPUT))["response"]

    assert response["citations"] == [{"source": "PIN guidance", "url": GUIDANCE_URL}]
    assert "verification" in response["checks_run"]
    assert any(r["code"] == "V010_CONTRADICTS_OFFICIAL_GUIDANCE" for r in response["reasons"])
    # i18n resolved it to real English, not the raw key.
    assert not any(r["message"].startswith("verification.") for r in response["reasons"])


async def _empty_allowlist() -> set[str]:
    return set()


@pytest.mark.asyncio
async def test_a_citation_url_missing_from_the_corpus_replaces_the_whole_response_with_the_static_fallback(tmp_path: Path) -> None:
    # The evidence carries a url, but the corpus allowlist no longer contains it
    # (e.g. the document was re-ingested without it between retrieval and respond).
    sm = await _corpus(tmp_path)
    config = build_domain_config(True, sm)
    config.citation_urls = _empty_allowlist
    agents = [
        RulesAgent(),
        VerificationAgent(
            sm, embedder=hash_embedder, min_score=0.2,
            model_caller=_json_caller({"signal": "malicious", "confidence": 0.9, "reason_codes": [], "evidence_ids": [1]}),
        ),
    ]
    response = (await build_graph(agents, config).ainvoke(INPUT))["response"]
    assert response == config.static_fallback  # fail closed: no unvalidated URL reaches a user


@pytest.mark.asyncio
async def test_not_applicable_verification_is_absent_from_checks_run_and_citations(tmp_path: Path) -> None:
    sm = await _corpus(tmp_path)
    graph = _graph(sm, {"signal": "not_addressed", "confidence": 0.0, "reason_codes": [], "evidence_ids": []})
    response = (await graph.ainvoke(INPUT))["response"]
    assert "verification" not in response["checks_run"]
    assert response["citations"] == []


@pytest.mark.asyncio
async def test_a_failing_verification_agent_floors_a_clean_message_at_caution(tmp_path: Path) -> None:
    sm = await _corpus(tmp_path)

    async def boom(system_prompt: str, text: str) -> str:
        raise RuntimeError("503 UNAVAILABLE")

    agents = [RulesAgent(), VerificationAgent(sm, embedder=hash_embedder, model_caller=boom, min_score=0.2)]
    # Shares words with the corpus (so retrieval succeeds) but trips no rule.
    state = {"raw_input": {"kind": "text", "text": "a upi pin is needed", "image_ref": None}, "money_already_lost": False}
    response = (await build_graph(agents, build_domain_config(True, sm)).ainvoke(state))["response"]
    assert response["verdict"]["level"] == "CAUTION"
    assert "couldn't fully check" in response["verdict_message"]


@pytest.mark.asyncio
async def test_no_citation_urls_provider_means_a_url_bearing_citation_fails_closed(tmp_path: Path) -> None:
    sm = await _corpus(tmp_path)
    config = build_domain_config(True, None)  # no sessionmaker -> no corpus allowlist
    assert config.citation_urls is None
    agents = [RulesAgent(), VerificationAgent(sm, embedder=hash_embedder, min_score=0.2,
              model_caller=_json_caller({"signal": "suspicious", "confidence": 0.7, "reason_codes": [], "evidence_ids": [1]}))]
    response = (await build_graph(agents, config).ainvoke(INPUT))["response"]
    assert response == config.static_fallback


@pytest.mark.asyncio
async def test_corpus_urls_provider_reflects_what_is_actually_stored(tmp_path: Path) -> None:
    sm = await _corpus(tmp_path)
    assert await corpus_urls(sm) == {GUIDANCE_URL}


# --- registration ---------------------------------------------------------------------


@pytest.fixture
def llm_env(monkeypatch):  # type: ignore[no-untyped-def]
    monkeypatch.setenv("MODEL_API_KEY", "k")
    monkeypatch.setenv("EMBEDDING_MODEL_NAME", "emb-model")
    monkeypatch.delenv("SURAKSHA_OFFLINE", raising=False)

    async def fake_check(provider: str, model: str, key: str) -> tuple[bool, str | None]:
        return True, None

    monkeypatch.setattr(register_module, "check_model_availability", fake_check)


@pytest.mark.asyncio
async def test_registered_when_key_embedding_model_and_a_populated_corpus_all_exist(llm_env, tmp_path: Path) -> None:
    sm = await _corpus(tmp_path)
    wiring = await build_suraksha_graph(sm)
    assert wiring.active_agents == ["rules", "pattern", "verification"]


@pytest.mark.asyncio
async def test_absent_when_the_corpus_is_empty(llm_env, caplog) -> None:
    sm = await make_test_sessionmaker()
    with caplog.at_level("WARNING"):
        wiring = await build_suraksha_graph(sm)
    assert wiring.active_agents == ["rules", "pattern"]
    assert "corpus is empty" in caplog.text


@pytest.mark.asyncio
async def test_absent_when_no_embedding_model_is_configured(llm_env, monkeypatch, tmp_path: Path) -> None:
    sm = await _corpus(tmp_path)
    monkeypatch.setenv("EMBEDDING_MODEL_NAME", "")  # blank, as .env.example ships it
    wiring = await build_suraksha_graph(sm)
    assert "verification" not in wiring.active_agents


@pytest.mark.asyncio
async def test_absent_without_a_database_handle(llm_env) -> None:
    wiring = await build_suraksha_graph(None)
    assert wiring.active_agents == ["rules", "pattern"]


@pytest.mark.asyncio
async def test_absent_when_offline_even_with_everything_else_configured(llm_env, monkeypatch, tmp_path: Path) -> None:
    sm = await _corpus(tmp_path)
    monkeypatch.setenv("SURAKSHA_OFFLINE", "1")
    wiring = await build_suraksha_graph(sm)
    assert wiring.active_agents == ["rules"]


@pytest.mark.asyncio
async def test_absent_when_the_model_is_unreachable_because_it_shares_the_llm_stack(llm_env, monkeypatch, tmp_path: Path) -> None:
    sm = await _corpus(tmp_path)

    async def dead(provider: str, model: str, key: str) -> tuple[bool, str | None]:
        return False, "model 'x' is not available: 404"

    monkeypatch.setattr(register_module, "check_model_availability", dead)
    wiring = await build_suraksha_graph(sm)
    assert wiring.active_agents == ["rules"]
    assert wiring.degraded_reason and "404" in wiring.degraded_reason


@pytest.mark.asyncio
async def test_an_unreadable_corpus_degrades_to_no_verification_instead_of_crashing_startup(llm_env) -> None:
    class _Broken:
        def __call__(self):  # type: ignore[no-untyped-def]
            raise RuntimeError("db unreachable")

    wiring = await build_suraksha_graph(_Broken())  # type: ignore[arg-type]
    assert wiring.active_agents == ["rules", "pattern"]
