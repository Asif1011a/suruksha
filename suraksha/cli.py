"""`python -m suraksha check "<message>"` -- runs the full M2 graph and prints the
fused verdict, resolved reasons, and reporting channel. Not asked for explicitly
in the M2 request, but kept in step with POST /v1/check so the CLI and API give
consistent answers for the same input instead of one still showing the old
single-agent M1 behavior.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from core import (
    config as _dotenv,  # noqa: F401 -- loads .env before anything below reads os.environ
)
from core.memory.repo import init_models, make_engine, make_sessionmaker
from core.rag.embedding import EmbeddingConfigError, default_embedder
from core.rag.ingest import IngestError, ingest_directory
from domains.suraksha.register import build_suraksha_graph


def _build_input(message: str, money_already_lost: bool) -> dict:
    return {
        "raw_input": {"kind": "text", "text": message, "image_ref": None},
        "money_already_lost": money_already_lost,
    }


async def _run_ingest(directory: str) -> int:
    """Chunk + embed a corpus directory into corpus_chunks (M6). Idempotent:
    re-running replaces each document's chunks. Fails loudly (non-zero exit)
    if no embedding model is configured -- never writes an empty/garbage index."""
    engine = make_engine()
    try:
        await init_models(engine)
        result = await ingest_directory(Path(directory), make_sessionmaker(engine), default_embedder, progress=print)
    except (EmbeddingConfigError, IngestError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        await engine.dispose()
    print(f"ingested {result.documents} document(s) / {result.chunks} chunk(s)")
    return 0


async def _run_check(message: str, money_already_lost: bool) -> int:
    # The DB handle exists only so the verification agent (needs the corpus) can
    # register, matching the API; `check` itself persists nothing.
    engine = make_engine()
    try:
        await init_models(engine)
        wiring = await build_suraksha_graph(make_sessionmaker(engine))
    except Exception:  # noqa: BLE001 -- no reachable DB just means no corpus: rules + pattern still run
        wiring = await build_suraksha_graph()
    result = await wiring.graph.ainvoke(_build_input(message, money_already_lost))
    await engine.dispose()
    response = result["response"]

    print(f"checks run: {', '.join(response['checks_run']) or 'none'}")
    print(f"verdict: {response['verdict']['level']} -- {response['verdict_message']}")
    if not response["reasons"]:
        print("fired rules: none")
    else:
        print("fired rules:")
        for reason in response["reasons"]:
            print(f"  - {reason['code']}: {reason['message']}")

    primary = response["action_plan"]["primary"]
    if primary:
        contact = primary["name"]
        if primary.get("phone"):
            contact += f", phone {primary['phone']}"
        if primary.get("url"):
            contact += f", {primary['url']}"
        print(f"report to: {contact}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="suraksha")
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="Check a message against the full pipeline")
    check.add_argument("message")
    check.add_argument(
        "--money-lost",
        action="store_true",
        dest="money_already_lost",
        help="You have already lost money as a result of this message",
    )
    ingest = sub.add_parser("ingest", help="Chunk and embed a corpus directory for the verification agent")
    ingest.add_argument("directory", help="directory of .md/.txt documents")
    args = parser.parse_args(argv)

    if args.command == "ingest":
        return asyncio.run(_run_ingest(args.directory))
    if args.command == "check":
        return asyncio.run(_run_check(args.message, args.money_already_lost))
    return 1
