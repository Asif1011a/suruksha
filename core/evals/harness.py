"""Runs a golden eval set against a compiled graph and collects EvalResults (see
docs/suraksha-architecture.md §10). Domain-agnostic: the caller supplies the
graph and the case list, both of which are domain-specific.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from core.evals.metrics import EvalResult


def load_golden_cases(path: str | Path) -> list[dict]:
    """Each line is a JSON object: {id, input, lang, label, category}. label is
    "scam" or "legit"."""
    cases = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                cases.append(json.loads(line))
    return cases


async def run_case(graph: Any, case: dict) -> EvalResult:
    start = time.perf_counter()
    result = await graph.ainvoke(
        {
            "raw_input": {"kind": "text", "text": case["input"], "image_ref": None},
            "money_already_lost": False,
        }
    )
    latency_ms = int((time.perf_counter() - start) * 1000)
    return EvalResult(
        case_id=case["id"],
        category=case["category"],
        true_label=case["label"],
        verdict_level=result["response"]["verdict"]["level"],
        latency_ms=latency_ms,
    )


async def run_eval(graph: Any, cases: list[dict]) -> list[EvalResult]:
    """Sequential, not parallel -- keeps --live runs from hammering the model API
    with concurrent requests, and keeps ordering predictable for debugging."""
    return [await run_case(graph, case) for case in cases]
