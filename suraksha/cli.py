"""`python -m suraksha check "<message>"` -- runs the rules agent and prints its finding."""
from __future__ import annotations

import argparse
import asyncio

from core.agents import registry
from domains.suraksha.agents.rules_agent import RulesAgent


def _build_state(message: str) -> dict:
    return {"extracted_text": message}


async def _run_check(message: str) -> int:
    registry.clear()
    registry.register(RulesAgent())
    finding = await registry.get("rules").run(_build_state(message))

    print(f"verdict: {finding.signal.upper()} (confidence {finding.confidence:.2f})")
    print("note: rules-agent signal only -- no cross-agent aggregation until M2")
    if finding.error:
        print(f"error: {finding.error}")
    if not finding.reasons:
        print("fired rules: none")
    else:
        print("fired rules:")
        for reason in finding.reasons:
            print(f"  - {reason.code}: {reason.message_key}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="suraksha")
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="Check a message against the rules engine")
    check.add_argument("message")
    args = parser.parse_args(argv)

    if args.command == "check":
        return asyncio.run(_run_check(args.message))
    return 1
