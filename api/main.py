"""FastAPI app exposing POST /v1/check and GET /healthz. Zero LLM outside the
configured pattern/vision models. See docs/suraksha-architecture.md §9.

/v1/check is multipart: a text field and/or an image field. Running the full
M2+ graph (aggregator + reporting router + i18n + output validator, plus M5's
vision extraction when an image is given) returns the fused SCAM/CAUTION/SAFE
verdict, resolved reasons, an action plan, and which checks actually ran.
"""
from __future__ import annotations

import hashlib
import os
import secrets
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from api.schemas import CheckResponse
from core import (
    config as _dotenv,  # noqa: F401 -- loads .env before anything below reads os.environ
)
from core.memory.repo import create_case, init_models, make_engine, make_sessionmaker
from core.vision.extract import sniff_image_mime_type, validate_image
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

    wiring = await build_suraksha_graph()
    app.state.graph = wiring.graph
    app.state.active_agents = wiring.active_agents
    app.state.vision_available = wiring.vision_available
    app.state.degraded_reason = wiring.degraded_reason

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
    return {
        "status": "degraded" if degraded else "ok",
        "active_agents": active,
        "vision_available": app.state.vision_available,
        "degraded_reason": app.state.degraded_reason if degraded else None,
    }


@app.post("/v1/check", response_model=CheckResponse)
async def check(
    text: Annotated[str | None, Form()] = None,
    client_id: Annotated[str | None, Form()] = None,
    store_text: Annotated[bool, Form()] = False,
    money_already_lost: Annotated[bool, Form()] = False,
    image: Annotated[UploadFile | None, File()] = None,
    session: AsyncSession = Depends(get_session),  # noqa: B008 -- FastAPI DI idiom
) -> CheckResponse:
    if not (text and text.strip()) and image is None:
        raise HTTPException(status_code=400, detail="Provide text, an image, or both.")

    image_bytes: bytes | None = None
    image_mime_type: str | None = None
    if image is not None:
        # Reject proactively, before this ever reaches the graph -- matching
        # domains/suraksha/register.py's unavailable-at-startup pattern for the
        # pattern agent. Accepting the image and letting normalize_node's
        # vision-unavailable path floor at CAUTION would technically work, but
        # would silently degrade instead of telling the caller why.
        if not app.state.vision_available:
            raise HTTPException(
                status_code=400,
                detail="Image checking is not available right now (no model configured). Please paste the message text instead.",
            )
        image_bytes = await image.read()
        validation_error = validate_image(image_bytes)
        if validation_error is not None:
            raise HTTPException(status_code=400, detail=validation_error)
        image_mime_type = sniff_image_mime_type(image_bytes)

    start = time.perf_counter()

    kind = "image" if image_bytes is not None else "text"
    result = await app.state.graph.ainvoke(
        {
            "raw_input": {
                "kind": kind,
                "text": text if kind == "text" else None,
                "image_ref": None,
                "image_bytes": image_bytes,
                "image_mime_type": image_mime_type,
            },
            "money_already_lost": money_already_lost,
        }
    )

    user_hash = _hash_user(client_id)
    raw_text = text if (store_text and kind == "text") else None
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
        input_kind=kind,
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
