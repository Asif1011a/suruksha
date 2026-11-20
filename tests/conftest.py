"""Shared test helpers. Import as `from conftest import make_case_state` (not
`tests.conftest`) -- an unrelated same-named `tests` package already installed
elsewhere on this machine's site-packages shadows the local tests/ directory for
any `tests.x` import done outside pytest's own rootdir-based collection.
"""
from __future__ import annotations

from core.orchestrator.state import CaseState


def make_case_state(text: str, *, money_already_lost: bool = False, verdict: dict | None = None) -> CaseState:
    """A fully-populated CaseState for tests that call an agent's run() directly,
    bypassing the graph's ingest/normalize nodes that would otherwise fill this in.
    """
    return {
        "case_id": "test-case",
        "trace_id": "test-trace",
        "raw_input": {"kind": "text", "text": text, "image_ref": None, "image_bytes": None, "image_mime_type": None},
        "language": "en",
        "extracted_text": text,
        "entities": {"urls": [], "upi_vpas": [], "phone_numbers": [], "amounts": [], "claimed_sender": None},
        "money_already_lost": money_already_lost,
        "findings": [],
        "verdict": verdict,
        "action_plan": None,
        "response": None,
    }


# --- RAG test helpers (M6): no network, no key, deterministic -----------------

import zlib

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from core.memory.models import EMBEDDING_DIM
from core.memory.repo import init_models, make_engine, make_sessionmaker


def hash_vector(text: str) -> list[float]:
    """Deterministic bag-of-words embedding: each lowercased word bumps one of
    EMBEDDING_DIM buckets. Texts sharing words have high cosine similarity,
    unrelated texts have ~0 -- enough to exercise ranking and the relevance floor
    for real, with no model."""
    vec = [0.0] * EMBEDDING_DIM
    for word in "".join(c.lower() if c.isalnum() else " " for c in text).split():
        vec[zlib.crc32(word.encode("utf-8")) % EMBEDDING_DIM] += 1.0
    return vec


async def hash_embedder(texts: list[str], task_type: str) -> list[list[float]]:
    return [hash_vector(t) for t in texts]


async def make_test_sessionmaker() -> async_sessionmaker[AsyncSession]:
    """A fresh in-memory SQLite DB with all tables created (incl. corpus_chunks)."""
    engine = make_engine("sqlite+aiosqlite:///:memory:")
    await init_models(engine)
    return make_sessionmaker(engine)
