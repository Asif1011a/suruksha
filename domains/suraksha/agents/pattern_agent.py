"""LLM pattern-matching agent -- the first LLM in the system (see
docs/suraksha-architecture.md §11). Structured JSON output only; the model
never returns free-form prose and is never trusted with a reporting phone
number or URL -- those still come only from i18n keys resolved at the
respond node, per docs/CLAUDE.md's "no agent ever returns an English
sentence" rule. Never raises: any parse/API/timeout failure becomes
signal="unknown" with `error` set.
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

from core.agents.base import Agent, AgentFinding, Evidence, Reason
from core.guardrails.input_filters import redact
from core.orchestrator.state import CaseState
from domains.suraksha.agents._language import language_note
from domains.suraksha.reason_codes import REASON_CODES

logger = logging.getLogger(__name__)

_PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "pattern.md"

_DEFAULT_PROVIDER = "gemini"
# A floating alias (Google repoints it to a newer snapshot over time), not a
# pinned dated model -- see docs/CLAUDE.md's note on this trade-off. Picked
# after gemini-1.5-flash (the previous pinned default) was retired out from
# under this API key: every live call silently 404'd into signal="unknown",
# which floors the verdict at CAUTION instead of ever actually classifying
# anything. The startup check in core/llm_provider.py now catches that
# specific failure mode loudly instead of letting it degrade silently again.
DEFAULT_MODEL_NAME = "gemini-flash-latest"
_DEFAULT_CACHE_SIZE = 256

# Deliberately shorter than the graph's own per-agent asyncio.wait_for
# (core/orchestrator/graph.py::_AGENT_TIMEOUT_SECONDS, 5.0s) -- see that
# constant's comment for why the nesting has to go this direction. Was 2.0s
# until a live eval run showed p95 latency landing right at that bound
# (2015ms across 135 cases): genuine, valid responses were being killed as
# timeouts under real network variance, not just genuinely slow/hung calls.
# 4.0s gives real responses room to land while still being a real bound, not
# a rubber-stamp.
_MODEL_TIMEOUT_SECONDS = 4.0

_VALID_SIGNALS = {"benign", "suspicious", "malicious"}

ModelCaller = Callable[[str, str], Awaitable[str]]


async def _call_gemini(model_name: str, api_key: str, system_prompt: str, text: str) -> str:
    from google import genai  # imported lazily: only needed on the real call path

    client = genai.Client(api_key=api_key)
    response = await client.aio.models.generate_content(
        model=model_name,
        contents=text,
        config={
            "system_instruction": system_prompt,
            "response_mime_type": "application/json",
        },
    )
    if response.text is None:
        # e.g. safety-filtered or empty candidate -- raise so run()'s try/except
        # turns this into a proper signal="unknown", instead of a None flowing
        # into json.loads() outside that try/except and raising uncaught.
        raise RuntimeError("model response had no text (blocked or empty candidate)")
    return response.text


async def _default_model_caller(system_prompt: str, text: str) -> str:
    # `or default`, not `.get(key, default)`: .env.example ships MODEL_NAME as
    # a present-but-blank line ("leave unset to use the floating-alias
    # default"). load_dotenv() sets os.environ["MODEL_NAME"] = "" for that
    # line -- present, not absent -- so .get(key, default) returns "" and the
    # default never kicks in. Found by actually following .env.example's own
    # instructions against a fresh clone: the model name reached the Gemini
    # API as an empty string ("ValueError: model is required"), not the
    # intended default.
    provider = os.environ.get("MODEL_PROVIDER") or _DEFAULT_PROVIDER
    if provider != "gemini":
        raise ValueError(f"unsupported MODEL_PROVIDER: {provider!r}")

    api_key = os.environ.get("MODEL_API_KEY")
    if not api_key:
        raise RuntimeError("MODEL_API_KEY is not set")

    model_name = os.environ.get("MODEL_NAME") or DEFAULT_MODEL_NAME
    return await _call_gemini(model_name, api_key, system_prompt, text)


def _normalize_for_cache(text: str) -> str:
    return " ".join(text.split()).lower()


def _unknown_finding(agent_name: str, latency_ms: int, error: str) -> AgentFinding:
    return AgentFinding(
        agent=agent_name,
        signal="unknown",
        confidence=0.0,
        reasons=[],
        evidence=[],
        latency_ms=latency_ms,
        error=error,
    )


class PatternAgent(Agent):
    name = "pattern"
    handles: ClassVar[set[str]] = {"text"}

    def __init__(
        self,
        model_caller: ModelCaller | None = None,
        cache_size: int = _DEFAULT_CACHE_SIZE,
    ) -> None:
        self._model_caller = model_caller or _default_model_caller
        self._system_prompt = _PROMPT_PATH.read_text(encoding="utf-8")
        self._cache_size = cache_size
        self._cache: OrderedDict[str, AgentFinding] = OrderedDict()
        self._evidence_source = (
            f"llm:{os.environ.get('MODEL_PROVIDER') or _DEFAULT_PROVIDER}/"
            f"{os.environ.get('MODEL_NAME') or DEFAULT_MODEL_NAME}"
        )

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

    def _parse_response(self, raw: str, latency_ms: int) -> AgentFinding:
        try:
            data: Any = json.loads(raw)
        except json.JSONDecodeError as exc:
            return _unknown_finding(self.name, latency_ms, f"malformed JSON: {exc}")

        if not isinstance(data, dict):
            return _unknown_finding(self.name, latency_ms, f"response was not a JSON object: {data!r}")

        signal = data.get("signal")
        if signal not in _VALID_SIGNALS:
            return _unknown_finding(self.name, latency_ms, f"invalid signal: {signal!r}")

        confidence = data.get("confidence")
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not (0.0 <= confidence <= 1.0):
            return _unknown_finding(self.name, latency_ms, f"confidence out of range or invalid: {confidence!r}")

        raw_codes = data.get("reason_codes")
        if not isinstance(raw_codes, list):
            return _unknown_finding(self.name, latency_ms, f"reason_codes was not a list: {raw_codes!r}")

        reasons: list[Reason] = []
        for code in raw_codes:
            if code in REASON_CODES:
                reasons.append(Reason(code=code, message_key=REASON_CODES[code]))
            else:
                logger.warning("pattern agent: model emitted unknown reason code %r; dropped", code)

        return AgentFinding(
            agent=self.name,
            signal=signal,
            confidence=float(confidence),
            reasons=reasons,
            evidence=[Evidence(source=self._evidence_source)],
            latency_ms=latency_ms,
        )

    async def run(self, state: CaseState) -> AgentFinding:
        start = time.perf_counter()
        text = state.get("extracted_text") or ""
        redacted_text = redact(text)
        language = state.get("language") or "en"
        # Language is part of the key: the same words can be classified under a
        # different prompt addendum, and the cached finding must match it.
        cache_key = hashlib.sha256(f"{language}\n{_normalize_for_cache(redacted_text)}".encode()).hexdigest()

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

        # Scoped to this one model call, deliberately -- not to any retry loop
        # around it (there is none here; a caller like evals/run_evals.py's
        # --live retry logic calls run() again from scratch for each attempt,
        # each getting its own fresh _MODEL_TIMEOUT_SECONDS budget). A
        # rate-limited or congested server can still take longer than this to
        # return its 429, though -- this then fires first, as a plain
        # TimeoutError with no HTTP status in it at all. Callers that want to
        # retry rate limits must treat a bare timeout as retryable too, not
        # just an explicit 429/RESOURCE_EXHAUSTED message (see
        # evals/run_evals.py::_RETRYABLE_ERROR_MARKERS).
        try:
            raw = await asyncio.wait_for(
                self._model_caller(self._system_prompt + language_note(language), redacted_text), timeout=_MODEL_TIMEOUT_SECONDS
            )
        except Exception as exc:  # noqa: BLE001 -- agents never raise
            return _unknown_finding(
                self.name, int((time.perf_counter() - start) * 1000), f"{type(exc).__name__}: {exc}"
            )

        finding = self._parse_response(raw, int((time.perf_counter() - start) * 1000))
        if finding.signal != "unknown":
            self._cache_put(cache_key, finding)
        return finding
