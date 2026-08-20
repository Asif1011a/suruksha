"""Screenshot -> structured text and entities via a multimodal model (see
docs/suraksha-architecture.md §11). Domain-agnostic: the caller supplies the
system prompt (what to extract, and in what vocabulary) and, on failure, has
no idea this module exists beyond an error string -- this file knows nothing
about fraud, UPI, or India.

Mirrors domains/suraksha/agents/pattern_agent.py's model-calling discipline
deliberately: structured JSON only, same env config (MODEL_PROVIDER/
MODEL_NAME/MODEL_API_KEY), and never raises -- malformed output, an API
error, or a timeout all become an empty result with `error` set, never an
exception. This is an input adapter (called from core/orchestrator/graph.py's
normalize node), not an Agent -- it has no `run(state)` and is never
registered.
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

_DEFAULT_PROVIDER = "gemini"
# See domains/suraksha/agents/pattern_agent.py::DEFAULT_MODEL_NAME for why this
# is a floating alias rather than a pinned dated model, and docs/CLAUDE.md for
# the trade-off. Duplicated rather than imported (core/ must never import from
# domains/) -- keep both in sync by hand if this changes.
_DEFAULT_MODEL_NAME = "gemini-flash-latest"

# Not nested under core/orchestrator/graph.py::_AGENT_TIMEOUT_SECONDS the way
# domains/suraksha/agents/pattern_agent.py::_MODEL_TIMEOUT_SECONDS is: this
# call happens in the normalize node, before the agent fan-out even starts,
# so no outer per-node asyncio.wait_for wraps it -- this is the only bound on
# it, self-contained. Matches the pattern agent's 4.0s (vision models are
# typically slower than a text-only call, if anything this could stand to be
# longer, not shorter).
_VISION_TIMEOUT_SECONDS = 4.0

_MAX_IMAGE_BYTES = 5 * 1024 * 1024
_ALLOWED_MIME_TYPES = {"image/jpeg", "image/png", "image/webp"}

# Magic-byte signatures -- the authoritative type check, not the client-supplied
# Content-Type header, which is unverified input. See sniff_image_mime_type().
# Public (not underscore-prefixed): evals/run_evals.py's mock vision caller and
# core/evals/harness.py reuse PNG_MAGIC as a prefix so fake "image bytes" (really
# just encoded golden-set text) still pass validate_image()'s type check.
JPEG_MAGIC = b"\xff\xd8\xff"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
WEBP_RIFF_MAGIC = b"RIFF"
WEBP_MAGIC = b"WEBP"

VisionCaller = Callable[[str, bytes, str], Awaitable[str]]


@dataclass
class VisionResult:
    extracted_text: str
    entities: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


def sniff_image_mime_type(data: bytes) -> str | None:
    """Authoritative image type check from the file's own magic bytes, not the
    client-supplied Content-Type header (which is unverified input -- a
    renamed file with a spoofed header would sail through a header-only check).
    Returns None if the bytes don't match a supported type."""
    if data.startswith(JPEG_MAGIC):
        return "image/jpeg"
    if data.startswith(PNG_MAGIC):
        return "image/png"
    if data[:4] == WEBP_RIFF_MAGIC and data[8:12] == WEBP_MAGIC:
        return "image/webp"
    return None


def validate_image(data: bytes) -> str | None:
    """Returns an error message if `data` fails size/type limits, else None."""
    if len(data) > _MAX_IMAGE_BYTES:
        return f"image is larger than {_MAX_IMAGE_BYTES // (1024 * 1024)}MB"
    mime_type = sniff_image_mime_type(data)
    if mime_type is None or mime_type not in _ALLOWED_MIME_TYPES:
        return "unsupported image type -- must be JPEG, PNG, or WebP"
    return None


async def _call_gemini_vision(model_name: str, api_key: str, system_prompt: str, image_bytes: bytes, mime_type: str) -> str:
    from google import genai  # imported lazily: only needed on the real call path
    from google.genai import types

    client = genai.Client(api_key=api_key)
    response = await client.aio.models.generate_content(
        model=model_name,
        contents=[types.Part.from_bytes(data=image_bytes, mime_type=mime_type)],
        config={
            "system_instruction": system_prompt,
            "response_mime_type": "application/json",
        },
    )
    if response.text is None:
        raise RuntimeError("model response had no text (blocked or empty candidate)")
    return response.text


async def _default_vision_caller(system_prompt: str, image_bytes: bytes, mime_type: str) -> str:
    import os

    provider = os.environ.get("MODEL_PROVIDER") or _DEFAULT_PROVIDER
    if provider != "gemini":
        raise ValueError(f"unsupported MODEL_PROVIDER: {provider!r}")

    api_key = os.environ.get("MODEL_API_KEY")
    if not api_key:
        raise RuntimeError("MODEL_API_KEY is not set")

    model_name = os.environ.get("MODEL_NAME") or _DEFAULT_MODEL_NAME
    return await _call_gemini_vision(model_name, api_key, system_prompt, image_bytes, mime_type)


def _parse_response(raw: str) -> VisionResult:
    try:
        data: Any = json.loads(raw)
    except json.JSONDecodeError as exc:
        return VisionResult(extracted_text="", error=f"malformed JSON: {exc}")

    if not isinstance(data, dict):
        return VisionResult(extracted_text="", error=f"response was not a JSON object: {data!r}")

    extracted_text = data.get("extracted_text")
    if not isinstance(extracted_text, str):
        return VisionResult(extracted_text="", error=f"extracted_text was not a string: {extracted_text!r}")

    entities = data.get("entities")
    if not isinstance(entities, dict):
        entities = {}

    return VisionResult(extracted_text=extracted_text, entities=entities)


async def extract(
    image_bytes: bytes,
    mime_type: str,
    system_prompt: str,
    caller: VisionCaller | None = None,
) -> VisionResult:
    """Never raises. Any failure (bad input, API error, timeout, malformed
    response) becomes a VisionResult with extracted_text="" and `error` set."""
    validation_error = validate_image(image_bytes)
    if validation_error is not None:
        return VisionResult(extracted_text="", error=validation_error)

    call = caller or _default_vision_caller
    try:
        raw = await asyncio.wait_for(call(system_prompt, image_bytes, mime_type), timeout=_VISION_TIMEOUT_SECONDS)
    except Exception as exc:  # noqa: BLE001 -- an input adapter that fails degrades, it does not raise
        return VisionResult(extracted_text="", error=f"{type(exc).__name__}: {exc}")

    return _parse_response(raw)
