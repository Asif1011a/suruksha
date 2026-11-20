"""RAG verification agent -- the third specialist (see docs/suraksha-architecture.md §11).

Grounds a message's claims against retrieved official guidance (the corpus in
domains/suraksha/corpus) instead of model memory. Flow: embed the redacted
message -> retrieve chunks above the relevance floor -> one model call
(message + numbered excerpts -> strict JSON) -> AgentFinding whose `evidence`
cites the source/url of the chunks used.

Deliberate design points:
- Retrieval query is the message itself, not a separately extracted claim: a
  second LLM round trip to "extract the claim" would not fit the latency
  budget, and short scam messages embed well as-is. The model, which sees both
  the message and the excerpts, picks out the checkable claim while judging it.
- Never raises. Real failures (embedding/model error, timeout, malformed
  output) become signal="unknown" with a plain error -> the aggregator's
  CAUTION floor, exactly like the pattern agent.
- **Not applicable is not a failure.** If nothing clears the relevance floor,
  or the excerpts don't address the message, the finding is signal="unknown"
  with error "not_applicable:..." (core/agents/base.py::NOT_APPLICABLE_PREFIX)
  -- an ungrounded answer from this agent is worse than none, but a message
  about something the corpus doesn't cover must not be floored at CAUTION just
  because of that (decision 15).
- Evidence is built by code from the chunks the model cited by number; the
  model never writes a source or URL (same discipline as reporting channels).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, ClassVar

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from core.agents.base import (
    NOT_APPLICABLE_PREFIX,
    Agent,
    AgentFinding,
    Evidence,
    Reason,
)
from core.guardrails.input_filters import redact
from core.orchestrator.state import CaseState
from core.rag.embedding import TASK_QUERY, Embedder, default_embedder
from core.rag.retrieve import (
    DEFAULT_TOP_K,
    RetrievedChunk,
    min_score_from_env,
    retrieve,
)
from domains.suraksha.agents.pattern_agent import (
    DEFAULT_MODEL_NAME,
    ModelCaller,
    _call_gemini,
)
from domains.suraksha.reason_codes import REASON_CODES

logger = logging.getLogger(__name__)

_PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "verification.md"
_DEFAULT_CACHE_SIZE = 128

# Embedding call + generation call, in sequence. Must stay below the graph's
# per-agent wrapper (core/orchestrator/graph.py::_AGENT_TIMEOUT_SECONDS, 8.0s)
# so this agent's own, specific timeout error is the one that surfaces.
_TOTAL_TIMEOUT_SECONDS = 6.5

_VALID_SIGNALS = {"benign", "suspicious", "malicious"}
_EXCERPT_CHARS = 240

Retriever = Callable[..., Awaitable[list[RetrievedChunk]]]


def _not_applicable(latency_ms: int, why: str) -> AgentFinding:
    return AgentFinding(
        agent="verification",
        signal="unknown",
        confidence=0.0,
        reasons=[],
        evidence=[],
        latency_ms=latency_ms,
        error=f"{NOT_APPLICABLE_PREFIX}{why}",
    )


def _failed(latency_ms: int, error: str) -> AgentFinding:
    return AgentFinding(
        agent="verification", signal="unknown", confidence=0.0, reasons=[], evidence=[], latency_ms=latency_ms, error=error
    )


async def _default_model_caller(system_prompt: str, text: str) -> str:
    # `or default`, not .get(k, default): blank .env values (bug 9).
    provider = os.environ.get("MODEL_PROVIDER") or "gemini"
    if provider != "gemini":
        raise ValueError(f"unsupported MODEL_PROVIDER: {provider!r}")
    api_key = os.environ.get("MODEL_API_KEY")
    if not api_key:
        raise RuntimeError("MODEL_API_KEY is not set")
    return await _call_gemini(os.environ.get("MODEL_NAME") or DEFAULT_MODEL_NAME, api_key, system_prompt, text)


def _build_user_content(message: str, chunks: list[RetrievedChunk]) -> str:
    lines = ["MESSAGE:", message, "", "GUIDANCE EXCERPTS:"]
    for i, chunk in enumerate(chunks, start=1):
        lines.append(f"[{i}] ({chunk.source}) {chunk.text}")
    return "\n".join(lines)


class VerificationAgent(Agent):
    name = "verification"
    handles: ClassVar[set[str]] = {"text"}

    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        *,
        embedder: Embedder | None = None,
        model_caller: ModelCaller | None = None,
        retriever: Retriever | None = None,
        min_score: float | None = None,
        top_k: int = DEFAULT_TOP_K,
        cache_size: int = _DEFAULT_CACHE_SIZE,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._embedder = embedder or default_embedder
        self._model_caller = model_caller or _default_model_caller
        self._retriever = retriever or retrieve
        self._min_score = min_score if min_score is not None else min_score_from_env()
        self._top_k = top_k
        self._system_prompt = _PROMPT_PATH.read_text(encoding="utf-8")
        self._cache_size = cache_size
        self._cache: OrderedDict[str, AgentFinding] = OrderedDict()

    def _cache_get(self, key: str) -> AgentFinding | None:
        finding = self._cache.get(key)
        if finding is not None:
            self._cache.move_to_end(key)
        return finding

    def _cache_put(self, key: str, finding: AgentFinding) -> None:
        self._cache[key] = finding
        self._cache.move_to_end(key)
        if len(self._cache) > self._cache_size:
            self._cache.popitem(last=False)

    def _parse(self, raw: str, chunks: list[RetrievedChunk], latency_ms: int) -> AgentFinding:
        try:
            data: Any = json.loads(raw)
        except json.JSONDecodeError as exc:
            return _failed(latency_ms, f"malformed JSON: {exc}")
        if not isinstance(data, dict):
            return _failed(latency_ms, f"response was not a JSON object: {data!r}")

        signal = data.get("signal")
        if signal == "not_addressed":
            return _not_applicable(latency_ms, "claim_not_addressed")
        if signal not in _VALID_SIGNALS:
            return _failed(latency_ms, f"invalid signal: {signal!r}")

        confidence = data.get("confidence")
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not (0.0 <= confidence <= 1.0):
            return _failed(latency_ms, f"confidence out of range or invalid: {confidence!r}")

        raw_codes = data.get("reason_codes")
        if not isinstance(raw_codes, list):
            return _failed(latency_ms, f"reason_codes was not a list: {raw_codes!r}")
        reasons: list[Reason] = []
        for code in raw_codes:
            if code in REASON_CODES and code.startswith("V"):
                reasons.append(Reason(code=code, message_key=REASON_CODES[code]))
            else:
                logger.warning("verification agent: model emitted unknown/foreign reason code %r; dropped", code)

        cited: list[RetrievedChunk] = []
        raw_ids = data.get("evidence_ids")
        if isinstance(raw_ids, list):
            for i in raw_ids:
                if isinstance(i, int) and not isinstance(i, bool) and 1 <= i <= len(chunks) and chunks[i - 1] not in cited:
                    cited.append(chunks[i - 1])
        # A grounded finding always cites something. If the model named no
        # valid excerpt, every retrieved chunk was in its context -- cite those.
        used = cited or chunks
        evidence = [Evidence(source=c.source, url=c.url, excerpt=c.text[:_EXCERPT_CHARS], citable=True) for c in used]

        return AgentFinding(
            agent=self.name,
            signal=signal,
            confidence=float(confidence),
            reasons=reasons,
            evidence=evidence,
            latency_ms=latency_ms,
        )

    async def _verify(self, text: str, language: str, start: float) -> AgentFinding:
        vectors = await self._embedder([text], TASK_QUERY)
        chunks = await self._retriever(self._sessionmaker, vectors[0], k=self._top_k, min_score=self._min_score)
        if not chunks:
            return _not_applicable(int((time.perf_counter() - start) * 1000), "no_grounding")
        system_prompt = self._system_prompt
        if language in ("ta", "hi", "mixed"):
            system_prompt += (
                f"\n\n## This message\n\nThe message's detected language is `{language}` "
                "(ta = Tamil, hi = Hindi, mixed = romanised/code-mixed Indian-language text)."
            )
        raw = await self._model_caller(system_prompt, _build_user_content(text, chunks))
        return self._parse(raw, chunks, int((time.perf_counter() - start) * 1000))

    async def run(self, state: CaseState) -> AgentFinding:
        start = time.perf_counter()
        text = redact(state.get("extracted_text") or "")
        if not text.strip():
            return _not_applicable(0, "no_text")
        language = state.get("language") or "en"
        cache_key = hashlib.sha256(f"{language}\n{' '.join(text.split()).lower()}".encode()).hexdigest()

        cached = self._cache_get(cache_key)
        if cached is not None:
            return AgentFinding(
                agent=cached.agent,
                signal=cached.signal,
                confidence=cached.confidence,
                reasons=cached.reasons,
                evidence=cached.evidence,
                latency_ms=int((time.perf_counter() - start) * 1000),
                error=cached.error,
            )

        try:
            finding = await asyncio.wait_for(self._verify(text, language, start), timeout=_TOTAL_TIMEOUT_SECONDS)
        except Exception as exc:  # noqa: BLE001 -- agents never raise
            return _failed(int((time.perf_counter() - start) * 1000), f"{type(exc).__name__}: {exc}")

        # Only a real signal is cached: not-applicable depends on corpus state
        # (it may be populated later) and failures must be retried.
        if finding.signal != "unknown":
            self._cache_put(cache_key, finding)
        return finding
