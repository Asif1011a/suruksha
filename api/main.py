"""FastAPI app exposing POST /v1/check and GET /healthz. Zero LLM. See
docs/suraksha-architecture.md §9.

Deliberately does not build the aggregator or a SCAM/CAUTION/SAFE verdict --
/v1/check returns the rules agent's raw AgentFinding, same as the CLI, with the
same "no cross-agent aggregation until M2" note. That fusion logic is M2.
"""
from __future__ import annotations

import hashlib
import os
import secrets
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from sqlalchemy.ext.asyncio import AsyncSession

from api.schemas import CheckRequest, CheckResponse, EvidenceOut, ReasonOut
from core.agents import registry
from core.memory.repo import create_case, init_models, make_engine, make_sessionmaker
from domains.suraksha.agents.rules_agent import RulesAgent

NOTE = "rules-agent signal only -- no cross-agent aggregation until M2"

# Falls back to a random per-process salt if unset, so user_hash stays stable for
# the life of one running process. Production deployments must set USER_HASH_SALT
# so hashes stay stable across restarts (otherwise the same client_id links to a
# different user_hash after every redeploy).
_USER_HASH_SALT = os.environ.get("USER_HASH_SALT") or secrets.token_hex(16)


def _hash_user(client_id: str | None) -> str:
    # No client_id -> a fresh random basis, so anonymous requests never collide
    # into one shared user_hash bucket.
    basis = client_id if client_id is not None else uuid.uuid4().hex
    return hashlib.sha256((_USER_HASH_SALT + basis).encode("utf-8")).hexdigest()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    engine = make_engine()
    await init_models(engine)
    app.state.engine = engine
    app.state.sessionmaker = make_sessionmaker(engine)

    registry.clear()
    registry.register(RulesAgent())

    yield

    await engine.dispose()


app = FastAPI(title="SurakshaAgent", lifespan=lifespan)


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.sessionmaker() as session:
        yield session


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok"}


@app.post("/v1/check", response_model=CheckResponse)
async def check(
    payload: CheckRequest, session: AsyncSession = Depends(get_session)  # noqa: B008 -- FastAPI DI idiom
) -> CheckResponse:
    start = time.perf_counter()
    finding = await registry.get("rules").run({"extracted_text": payload.text})

    trace_id = str(uuid.uuid4())
    user_hash = _hash_user(payload.client_id)
    raw_text = payload.text if payload.store_text else None
    latency_ms = int((time.perf_counter() - start) * 1000)

    case = await create_case(
        session,
        user_hash=user_hash,
        trace_id=trace_id,
        raw_text=raw_text,
        latency_ms=latency_ms,
        finding=finding,
    )

    return CheckResponse(
        case_id=str(case.id),
        trace_id=trace_id,
        signal=finding.signal,
        confidence=finding.confidence,
        reasons=[ReasonOut(code=r.code, message_key=r.message_key, params=r.params) for r in finding.reasons],
        evidence=[EvidenceOut(source=e.source, url=e.url, excerpt=e.excerpt) for e in finding.evidence],
        error=finding.error,
        note=NOTE,
    )
