#!/usr/bin/env python
"""Runs docs/DEMO.md's fixed five-message sequence against a running API
server, live, once -- so the actual demo (and any rehearsal of it) makes
zero live model calls afterward.

    python scripts/warm_demo_cache.py                                # http://localhost:8000
    python scripts/warm_demo_cache.py --base-url http://localhost:8123

This warms two different caches, for two different reasons:

  - domains/suraksha/agents/pattern_agent.py::PatternAgent's own in-process
    LRU cache, keyed on the normalized/redacted message text. This is what
    actually protects the live demo: as long as the server process started
    here isn't restarted between running this script and running the demo,
    resubmitting the same five messages during the real thing hits this
    cache, not the model. It does NOT survive a server restart -- there is
    no way around that; a process-memory cache can't. Run this script
    shortly before the audience arrives, against the exact server process
    the demo will use, and don't restart uvicorn in between.
  - evals/results/.live_cache.json (see evals/run_evals.py), keyed the same
    way evals/run_evals.py keys it (input + kind + MODEL_NAME), so the same
    five checks don't also cost quota the next time a --live eval run
    happens to cover overlapping input. This one *does* survive a restart,
    but it's evals/run_evals.py that reads it, not the live API server --
    it's a bonus, not what makes the demo itself free.

Requires a server already running (see docs/DEMO.md's Setup section) with a
real MODEL_API_KEY -- checked via GET /healthz before spending anything.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import TypedDict

# scripts/ isn't a package, so `python scripts/warm_demo_cache.py` doesn't put
# the repo root on sys.path the way `python -m suraksha` or pytest's
# pythonpath do -- same reasoning as evals/run_evals.py's identical line.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx

from core import (
    config as _dotenv,  # noqa: F401 -- loads .env before anything below reads os.environ
)
from domains.suraksha.agents.pattern_agent import DEFAULT_MODEL_NAME

_ROOT = Path(__file__).resolve().parent.parent
_LIVE_CACHE_PATH = _ROOT / "evals" / "results" / ".live_cache.json"

class DemoMessage(TypedDict):
    id: str
    text: str
    money_already_lost: bool


# Exact text from docs/DEMO.md's "The message sequence" section -- keep these
# two in sync by hand if either changes. There's no single source of truth
# shared between a markdown runbook and this script; a mismatch here would
# mean this warms the wrong cache entries for what the demo actually submits.
DEMO_MESSAGES: list[DemoMessage] = [
    {
        "id": "demo-1-upi-pin",
        "text": "Congratulations! You have received a refund of Rs 500. Enter your UPI PIN to receive the amount.",
        "money_already_lost": False,
    },
    {
        "id": "demo-2-digital-arrest",
        "text": "This is the Enforcement Directorate. There is a warrant for your arrest. Pay a settlement fine immediately to avoid arrest.",
        "money_already_lost": False,
    },
    {
        "id": "demo-3-kyc-phishing",
        "text": "Your SBI KYC has expired. Update immediately at http://sbi-verify-kyc.co",
        "money_already_lost": False,
    },
    {
        "id": "demo-4-legit",
        "text": "Rs.2,000 debited from A/c XX8891 on 12-03. Not you? Call 1800-425-3800.",
        "money_already_lost": False,
    },
    {
        "id": "demo-5-money-lost",
        "text": "I already sent money to a fake customer support number.",
        "money_already_lost": True,
    },
]


def _case_cache_key(text: str, model_name: str) -> str:
    # Matches evals/run_evals.py::_case_cache_key's basis exactly (input +
    # kind + model_name) so a demo message that happens to match a golden-set
    # case's exact text is treated as the same cache entry, not a duplicate.
    basis = json.dumps({"input": text, "kind": "text", "model_name": model_name}, sort_keys=True)
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()


def _load_cache(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def _save_cache(path: Path, cache: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cache, indent=2, sort_keys=True), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Warm the demo message cache against a running API server")
    parser.add_argument(
        "--base-url", default="http://localhost:8000", help="the running API server to warm (default: %(default)s)"
    )
    args = parser.parse_args(argv)

    with httpx.Client(base_url=args.base_url, timeout=30.0) as client:
        health = client.get("/healthz").json()
        if "pattern" not in health.get("active_agents", []):
            raise SystemExit(
                f"pattern agent isn't active on {args.base_url} "
                f"(degraded_reason: {health.get('degraded_reason')!r}) -- nothing to warm. "
                "Start the server with a working MODEL_API_KEY first (see docs/DEMO.md)."
            )

        model_name = os.environ.get("MODEL_NAME") or DEFAULT_MODEL_NAME  # `or`: blank .env value (bug 9)
        cache = _load_cache(_LIVE_CACHE_PATH)

        print(f"warming {args.base_url} and {_LIVE_CACHE_PATH} with {len(DEMO_MESSAGES)} message(s)...\n")
        for case in DEMO_MESSAGES:
            start = time.perf_counter()
            response = client.post(
                "/v1/check",
                data={"text": case["text"], "money_already_lost": "true" if case["money_already_lost"] else "false"},
            )
            latency_ms = int((time.perf_counter() - start) * 1000)
            response.raise_for_status()
            body = response.json()
            abstained = "pattern" not in body["checks_run"]
            print(f"  {case['id']}: {body['verdict']['level']} ({latency_ms}ms, checks_run={body['checks_run']})")

            key = _case_cache_key(case["text"], model_name)
            cache[key] = {"verdict_level": body["verdict"]["level"], "latency_ms": latency_ms, "abstained": abstained}

        _save_cache(_LIVE_CACHE_PATH, cache)
        print(f"\nwrote {_LIVE_CACHE_PATH}")
        print(
            "\nThe API server's own pattern-agent cache is now warm for these five messages too -- "
            "as long as this same server process keeps running (don't restart uvicorn before the demo), "
            "resubmitting them costs zero live model calls."
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
