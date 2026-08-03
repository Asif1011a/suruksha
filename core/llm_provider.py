"""Verifies a configured LLM model is actually reachable, once, at startup --
rather than every caller discovering a stale or misspelled MODEL_NAME by
404ing on every single live request. Domain-agnostic: takes provider/model/
key as plain strings and knows nothing about fraud or Suraksha.

`prober` mirrors the ModelCaller injection pattern used by
domains/suraksha/agents/pattern_agent.py and core/vision/extract.py, for the
same reason: tests can swap in a fake without a real network call or a real
API key.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

_CHECK_TIMEOUT_SECONDS = 5.0

ModelProber = Callable[[str, str, str], Awaitable[None]]


async def _default_prober(provider: str, model_name: str, api_key: str) -> None:
    if provider != "gemini":
        raise ValueError(f"unsupported MODEL_PROVIDER: {provider!r}")

    from google import genai  # imported lazily: only needed on the real call path

    client = genai.Client(api_key=api_key)
    await asyncio.wait_for(client.aio.models.get(model=model_name), timeout=_CHECK_TIMEOUT_SECONDS)


async def check_model_availability(
    provider: str, model_name: str, api_key: str, prober: ModelProber | None = None
) -> tuple[bool, str | None]:
    """Returns (available, reason). `reason` is None iff available is True."""
    prober = prober or _default_prober
    try:
        await prober(provider, model_name, api_key)
    except Exception as exc:  # noqa: BLE001 -- a failed availability check degrades the caller, it does not raise
        return False, f"model {model_name!r} is not available: {type(exc).__name__}: {exc}"
    return True, None
