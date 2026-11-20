"""Runs a golden eval set against a compiled graph and collects EvalResults (see
docs/suraksha-architecture.md §10). Domain-agnostic: the caller supplies the
graph and the case list, both of which are domain-specific.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from core.agents.base import is_failed
from core.evals.metrics import EvalResult
from core.vision.extract import PNG_MAGIC


def load_golden_cases(path: str | Path) -> list[dict]:
    """Each line is a JSON object: {id, input, lang, label, category, kind?}.
    label is "scam" or "legit". kind defaults to "text" if absent; for
    "image" cases, `input` holds the text a screenshot would OCR to, not real
    image bytes -- see run_case()'s encoding convention."""
    cases = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                cases.append(json.loads(line))
    return cases


def raw_input_for(case: dict) -> dict:
    if case.get("kind") == "image":
        # No real image files exist for the golden set (see evals/run_evals.py's
        # _mock_vision_caller) -- the case's "input" text is carried through as
        # PNG_MAGIC + UTF-8 bytes standing in for an image (the prefix is
        # required: core/vision/extract.py's validate_image() checks real magic
        # bytes before any caller runs, so bare encoded text would always be
        # rejected as an unsupported type regardless of what the mock caller
        # would have returned). The mock vision caller strips the prefix back
        # off and decodes the rest. Real (non-mock) image bytes would need an
        # actual asset on disk; --live against these cases isn't meaningful
        # without one.
        return {
            "kind": "image",
            "text": None,
            "image_ref": None,
            "image_bytes": PNG_MAGIC + case["input"].encode("utf-8"),
            "image_mime_type": "image/png",
        }
    return {"kind": "text", "text": case["input"], "image_ref": None}


async def run_case(graph: Any, case: dict) -> EvalResult:
    start = time.perf_counter()
    result = await graph.ainvoke(
        {
            "raw_input": raw_input_for(case),
            "money_already_lost": False,
        }
    )
    latency_ms = int((time.perf_counter() - start) * 1000)
    # A finding of signal="unknown" means an agent didn't actually check this
    # case (unavailable, timed out, rate-limited, malformed response) -- the
    # verdict still floors to CAUTION per the aggregator's fail-safe, but that
    # floor must not be scored as a real classification. See
    # core/evals/metrics.py's module docstring for why this matters.
    abstained = any(is_failed(f) for f in result["findings"])
    return EvalResult(
        case_id=case["id"],
        category=case["category"],
        true_label=case["label"],
        verdict_level=result["response"]["verdict"]["level"],
        latency_ms=latency_ms,
        abstained=abstained,
        lang=case.get("lang", "en"),
    )


async def run_eval(graph: Any, cases: list[dict]) -> list[EvalResult]:
    """Sequential, not parallel -- keeps --live runs from hammering the model API
    with concurrent requests, and keeps ordering predictable for debugging."""
    return [await run_case(graph, case) for case in cases]
