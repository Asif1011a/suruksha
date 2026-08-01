"""FastAPI app exposing POST /v1/check and GET /healthz. Zero LLM. See
docs/suraksha-architecture.md §9.

/v1/check now runs the full M2 graph (aggregator + reporting router + i18n +
output validator) and returns the fused SCAM/CAUTION/SAFE verdict, resolved
reasons, and an action plan -- the M1 "no cross-agent aggregation until M2"
caveat is gone.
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

from api.schemas import CheckRequest, CheckResponse
from core.memory.repo import create_case, init_models, make_engine, make_sessionmaker
from domains.suraksha.register import build_suraksha_graph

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

    wiring = build_suraksha_graph()
    app.state.graph = wiring.graph
    app.state.active_agents = wiring.active_agents

    yield

    await engine.dispose()


app = FastAPI(title="SurakshaAgent", lifespan=lifespan)


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.sessionmaker() as session:
        yield session


@app.get("/healthz")
async def healthz() -> dict:
    active = app.state.active_agents
    degraded = "pattern" not in active
    return {"status": "degraded" if degraded else "ok", "active_agents": active}


@app.post("/v1/check", response_model=CheckResponse)
async def check(
    payload: CheckRequest, session: AsyncSession = Depends(get_session)  # noqa: B008 -- FastAPI DI idiom
) -> CheckResponse:
    start = time.perf_counter()

    result = await app.state.graph.ainvoke(
        {
            "raw_input": {"kind": "text", "text": payload.text, "image_ref": None},
            "money_already_lost": payload.money_already_lost,
        }
    )

    user_hash = _hash_user(payload.client_id)
    raw_text = payload.text if payload.store_text else None
    latency_ms = int((time.perf_counter() - start) * 1000)

    case = await create_case(
        session,
        case_id=uuid.UUID(result["case_id"]),
        user_hash=user_hash,
        trace_id=result["trace_id"],
        raw_text=raw_text,
        latency_ms=latency_ms,
        findings=result["findings"],
        verdict=result["verdict"],
    )

    response = result["response"]
    return CheckResponse(
        case_id=str(case.id),
        trace_id=result["trace_id"],
        verdict=response["verdict"],
        verdict_message=response["verdict_message"],
        reasons=response["reasons"],
        action_plan=response["action_plan"],
        checks_run=response["checks_run"],
    )
