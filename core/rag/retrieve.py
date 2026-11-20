"""Similarity search over the ingested corpus (see docs/suraksha-architecture.md §12).

Two backends, same contract:
- Postgres: pgvector's cosine-distance operator (`<=>`), served by the hnsw
  index from migration 0002.
- SQLite (local dev, tests): no pgvector exists, so every stored vector is
  loaded and cosine similarity is computed in Python. That is O(corpus size)
  per query -- fine for a corpus of hundreds of chunks, the wrong tool for
  millions; Postgres is the scaling path.

A relevance floor is applied in both: retrieving the least-bad chunk from an
irrelevant corpus is worse than retrieving nothing, so below `min_score` a
chunk is simply not returned.
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from core.memory.models import CorpusChunk

DEFAULT_MIN_SCORE = 0.6
DEFAULT_TOP_K = 4


@dataclass
class RetrievedChunk:
    source: str
    url: str | None
    text: str
    score: float


def min_score_from_env() -> float:
    raw = os.environ.get("RAG_MIN_SCORE")
    try:
        return float(raw) if raw else DEFAULT_MIN_SCORE
    except ValueError:
        return DEFAULT_MIN_SCORE


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


async def corpus_size(sessionmaker: async_sessionmaker[AsyncSession]) -> int:
    async with sessionmaker() as session:
        return int((await session.execute(select(func.count()).select_from(CorpusChunk))).scalar_one())


async def corpus_urls(sessionmaker: async_sessionmaker[AsyncSession]) -> set[str]:
    """Every distinct url currently stored on a corpus chunk -- the allowlist the
    output validator applies to citations (see core/guardrails/output_validator.py)."""
    async with sessionmaker() as session:
        rows = await session.execute(select(CorpusChunk.url).where(CorpusChunk.url.is_not(None)).distinct())
        return {u for (u,) in rows if u}


async def retrieve(
    sessionmaker: async_sessionmaker[AsyncSession],
    query_vec: list[float],
    *,
    k: int = DEFAULT_TOP_K,
    min_score: float | None = None,
) -> list[RetrievedChunk]:
    floor = DEFAULT_MIN_SCORE if min_score is None else min_score
    async with sessionmaker() as session:
        if session.get_bind().dialect.name == "postgresql":
            hits = await _retrieve_pgvector(session, query_vec, k)
        else:
            hits = await _retrieve_bruteforce(session, query_vec, k)
    return [h for h in hits if h.score >= floor]


async def _retrieve_pgvector(session: AsyncSession, query_vec: list[float], k: int) -> list[RetrievedChunk]:
    literal = "[" + ",".join(repr(float(x)) for x in query_vec) + "]"
    rows = await session.execute(
        text(
            "SELECT source, url, text, 1 - (embedding <=> CAST(:q AS vector)) AS score "
            "FROM corpus_chunks ORDER BY embedding <=> CAST(:q AS vector) LIMIT :k"
        ),
        {"q": literal, "k": k},
    )
    return [RetrievedChunk(source=r.source, url=r.url, text=r.text, score=float(r.score)) for r in rows]


async def _retrieve_bruteforce(session: AsyncSession, query_vec: list[float], k: int) -> list[RetrievedChunk]:
    rows = (await session.execute(select(CorpusChunk))).scalars().all()
    scored = [
        RetrievedChunk(source=c.source, url=c.url, text=c.text, score=cosine(query_vec, list(c.embedding)))
        for c in rows
    ]
    scored.sort(key=lambda h: h.score, reverse=True)
    return scored[:k]
