"""Mocked-caller tests for core/vision/extract.py: every failure path must
degrade to an empty VisionResult with `error` set and never raise, and
size/type validation must reject before any model call is even attempted.
"""
from __future__ import annotations

import json

import pytest

from core.vision import extract as vision_extract_module
from core.vision.extract import extract, sniff_image_mime_type, validate_image

_JPEG_MAGIC = b"\xff\xd8\xff"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _webp(size: int = 20) -> bytes:
    return b"RIFF" + b"\x00\x00\x00\x00" + b"WEBP" + b"0" * size


def test_sniff_recognizes_jpeg_png_webp() -> None:
    assert sniff_image_mime_type(_JPEG_MAGIC + b"rest") == "image/jpeg"
    assert sniff_image_mime_type(_PNG_MAGIC + b"rest") == "image/png"
    assert sniff_image_mime_type(_webp()) == "image/webp"


def test_sniff_rejects_unrecognized_bytes() -> None:
    assert sniff_image_mime_type(b"GIF89a" + b"0" * 20) is None
    assert sniff_image_mime_type(b"not an image at all") is None


def test_validate_image_rejects_oversize(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vision_extract_module, "_MAX_IMAGE_BYTES", 10)
    error = validate_image(_PNG_MAGIC + b"0" * 20)
    assert error is not None
    assert "larger than" in error


def test_validate_image_rejects_wrong_type() -> None:
    error = validate_image(b"GIF89a" + b"0" * 20)
    assert error is not None
    assert "unsupported image type" in error


def test_validate_image_accepts_supported_type() -> None:
    assert validate_image(_PNG_MAGIC + b"0" * 20) is None


@pytest.mark.asyncio
async def test_extract_rejects_before_calling_model(monkeypatch: pytest.MonkeyPatch) -> None:
    called = False

    async def caller(system_prompt: str, image_bytes: bytes, mime_type: str) -> str:
        nonlocal called
        called = True
        return json.dumps({"extracted_text": "should not get here", "entities": {}})

    result = await extract(b"not an image", "image/png", "sys", caller=caller)

    assert called is False
    assert result.extracted_text == ""
    assert result.error is not None
    assert "unsupported image type" in result.error


@pytest.mark.asyncio
async def test_extract_valid_response() -> None:
    async def caller(system_prompt: str, image_bytes: bytes, mime_type: str) -> str:
        return json.dumps(
            {
                "extracted_text": "Enter your UPI PIN to receive the refund",
                "entities": {"urls": [], "phone_numbers": [], "amounts": [500], "claimed_sender": "PhonePe"},
            }
        )

    result = await extract(_PNG_MAGIC + b"0" * 20, "image/png", "sys", caller=caller)

    assert result.error is None
    assert result.extracted_text == "Enter your UPI PIN to receive the refund"
    assert result.entities["claimed_sender"] == "PhonePe"


@pytest.mark.asyncio
async def test_extract_malformed_json_yields_error() -> None:
    async def caller(system_prompt: str, image_bytes: bytes, mime_type: str) -> str:
        return "not json at all"

    result = await extract(_PNG_MAGIC + b"0" * 20, "image/png", "sys", caller=caller)

    assert result.extracted_text == ""
    assert result.error is not None
    assert "malformed JSON" in result.error


@pytest.mark.asyncio
async def test_extract_missing_extracted_text_field_yields_error() -> None:
    async def caller(system_prompt: str, image_bytes: bytes, mime_type: str) -> str:
        return json.dumps({"entities": {}})

    result = await extract(_PNG_MAGIC + b"0" * 20, "image/png", "sys", caller=caller)

    assert result.error is not None
    assert "extracted_text" in result.error


@pytest.mark.asyncio
async def test_extract_api_error_yields_error() -> None:
    async def caller(system_prompt: str, image_bytes: bytes, mime_type: str) -> str:
        raise RuntimeError("503 Service Unavailable")

    result = await extract(_PNG_MAGIC + b"0" * 20, "image/png", "sys", caller=caller)

    assert result.extracted_text == ""
    assert result.error is not None
    assert "503 Service Unavailable" in result.error


@pytest.mark.asyncio
async def test_extract_timeout_yields_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vision_extract_module, "_VISION_TIMEOUT_SECONDS", 0.05)

    async def caller(system_prompt: str, image_bytes: bytes, mime_type: str) -> str:
        import asyncio

        await asyncio.sleep(0.3)
        return json.dumps({"extracted_text": "too slow", "entities": {}})

    result = await extract(_PNG_MAGIC + b"0" * 20, "image/png", "sys", caller=caller)

    assert result.extracted_text == ""
    assert result.error is not None
    assert "Timeout" in result.error or "timeout" in result.error
