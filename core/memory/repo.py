"""Async persistence layer over the SQLAlchemy models (see docs/suraksha-architecture.md §8)."""
from __future__ import annotations

import dataclasses
import os
import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool

from core.agents.base import AgentFinding
from core.memory.models import Base, Case, Finding, RuleFired

DEFAULT_DATABASE_URL = "postgresql+asyncpg://suraksha:suraksha@localhost:5432/suraksha"


def make_engine(database_url: str | None = None) -> AsyncEngine:
    url = database_url or os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL)
    if url.startswith("sqlite"):
        # In-memory SQLite (used in tests) needs a single shared connection, or each
        # session gets its own empty :memory: database.
        return create_async_engine(url, poolclass=StaticPool, connect_args={"check_same_thread": False})
    return create_async_engine(url)


def make_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def init_models(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        if engine.dialect.name == "postgresql":
            # corpus_chunks.embedding is a pgvector column; the extension has
            # to exist before create_all (the pgvector/pgvector image ships it
            # but doesn't enable it per-database).
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.run_sync(Base.metadata.create_all)


def _serialize(items: list) -> list[dict]:
    return [dataclasses.asdict(item) for item in items]


async def create_case(
    session: AsyncSession,
    *,
    case_id: uuid.UUID,
    user_hash: str,
    trace_id: str,
    raw_text: str | None,
    latency_ms: int,
    findings: list[AgentFinding],
    verdict: dict | None,
    input_kind: str = "text",
    language: str | None = None,
) -> Case:
    case = Case(
        id=case_id,
        user_hash=user_hash,
        input_kind=input_kind,
        language=language,
        raw_text=raw_text,
        latency_ms=latency_ms,
        trace_id=trace_id,
        verdict_level=verdict.get("level") if verdict else None,
        verdict_score=verdict.get("score") if verdict else None,
    )
    session.add(case)
    await session.flush()

    for finding in findings:
        session.add(
            Finding(
                case_id=case.id,
                agent=finding.agent,
                signal=finding.signal,
                confidence=finding.confidence,
                reasons=_serialize(finding.reasons),
                evidence=_serialize(finding.evidence),
                latency_ms=finding.latency_ms,
            )
        )
        for reason in finding.reasons:
            session.add(RuleFired(case_id=case.id, rule_id=reason.code))

    await session.commit()
    await session.refresh(case)
    return case
