"""FastAPI app exposing POST /v1/check, POST /v1/check/stream and GET /healthz.
Zero LLM outside the configured pattern/vision/verification models. See
docs/suraksha-architecture.md §9.

/v1/check is multipart: a text field and/or an image field. Running the full
graph (aggregator + reporting router + i18n + output validator, plus M5's
vision extraction when an image is given, plus the optional M6 verification
agent) returns the fused SCAM/CAUTION/SAFE verdict, resolved reasons, an action
plan, citations, and which checks actually ran.

/v1/check/stream takes the same fields and streams newline-delimited JSON
events while the graph runs, so a slow model never means a blank screen:

    {"event": "started", "checks": ["rules", "pattern", ...]}
    {"event": "provisional", "result": {...}}      # only for a CRITICAL rule: SCAM
    {"event": "check_done", "name": "rules", "status": "done"}
    ...
    {"event": "final", "result": {...}}            # same body as /v1/check
    {"event": "error", "detail": "..."}            # instead of final, on failure

`provisional` is deliberately emitted ONLY when a critical rule fired: the
aggregator's critical-rule override (DESIGN_DECISIONS decision 3) makes that
SCAM unsoftenable by any model, so it cannot be contradicted by the final
result. A non-critical rules result is never shown early -- a premature SAFE
or CAUTION that later flips is worse, for someone who is panicking, than a
progress indicator.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from api.schemas import CheckResponse
from core import (
    config as _dotenv,  # noqa: F401 -- loads .env before anything below reads os.environ
)
from core.agents.base import AgentFinding, is_failed, is_not_applicable
from core.memory.repo import create_case, init_models, make_engine, make_sessionmaker
from core.vision.extract import sniff_image_mime_type, validate_image
from domains.suraksha.register import build_suraksha_graph

# Falls back to a random per-process salt if unset, so user_hash stays stable for
# the life of one running process. Production deployments must set USER_HASH_SALT
# so hashes stay stable across restarts (otherwise the same client_id links to a
# different user_hash after every redeploy).
_USER_HASH_SALT = os.environ.get("USER_HASH_SALT") or secrets.token_hex(16)

_LANG_CHOICES = {"auto", "en", "ta", "hi"}
_STREAM_ERROR_DETAIL = "Something went wrong while checking this message. Please try again."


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

    wiring = await build_suraksha_graph(app.state.sessionmaker)
    app.state.graph = wiring.graph
    app.state.rules_graph = wiring.rules_graph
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


def _language_hint(lang: str | None) -> str | None:
    """None/"auto" -> detect; "en"/"ta"/"hi" -> the user's override. Anything
    else is a client bug, answered plainly rather than silently ignored."""
    if lang is None or lang == "" or lang == "auto":
        return None
    if lang not in _LANG_CHOICES:
        raise HTTPException(status_code=400, detail="Unsupported language. Choose auto, en, ta or hi.")
    return lang


async def _read_input(text: str | None, image: UploadFile | None) -> tuple[str, bytes | None, str | None]:
    """Validate the request body; returns (kind, image_bytes, image_mime_type).
    Raises HTTPException(400) with a plain-language message -- always before any
    streaming starts, so a bad request is a normal 400, not a half-open stream."""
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

    return ("image" if image_bytes is not None else "text"), image_bytes, image_mime_type


def _graph_input(
    kind: str,
    text: str | None,
    image_bytes: bytes | None,
    image_mime_type: str | None,
    money_already_lost: bool,
    language_hint: str | None = None,
) -> dict:
    return {
        "language_hint": language_hint,
        "raw_input": {
            "kind": kind,
            "text": text if kind == "text" else None,
            "image_ref": None,
            "image_bytes": image_bytes,
            "image_mime_type": image_mime_type,
        },
        "money_already_lost": money_already_lost,
    }


async def _persist(
    session: AsyncSession,
    *,
    result: dict,
    kind: str,
    client_id: str | None,
    raw_text: str | None,
    latency_ms: int,
) -> CheckResponse:
    case = await create_case(
        session,
        case_id=uuid.UUID(result["case_id"]),
        user_hash=_hash_user(client_id),
        trace_id=result["trace_id"],
        raw_text=raw_text,
        latency_ms=latency_ms,
        findings=result["findings"],
        verdict=result["verdict"],
        input_kind=kind,
        language=result.get("language"),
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
        citations=response.get("citations", []),
        language=response.get("language", "en"),
    )


@app.post("/v1/check", response_model=CheckResponse)
async def check(
    text: Annotated[str | None, Form()] = None,
    client_id: Annotated[str | None, Form()] = None,
    store_text: Annotated[bool, Form()] = False,
    money_already_lost: Annotated[bool, Form()] = False,
    lang: Annotated[str | None, Form()] = None,
    image: Annotated[UploadFile | None, File()] = None,
    session: AsyncSession = Depends(get_session),  # noqa: B008 -- FastAPI DI idiom
) -> CheckResponse:
    hint = _language_hint(lang)
    kind, image_bytes, image_mime_type = await _read_input(text, image)

    start = time.perf_counter()
    result = await app.state.graph.ainvoke(
        _graph_input(kind, text, image_bytes, image_mime_type, money_already_lost, hint)
    )
    latency_ms = int((time.perf_counter() - start) * 1000)

    return await _persist(
        session,
        result=result,
        kind=kind,
        client_id=client_id,
        raw_text=text if (store_text and kind == "text") else None,
        latency_ms=latency_ms,
    )


def _event(payload: dict[str, Any]) -> bytes:
    return (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")


def _check_status(finding: AgentFinding) -> str:
    if is_failed(finding):
        return "failed"
    if is_not_applicable(finding):
        return "skipped"
    return "done"


@app.post("/v1/check/stream")
async def check_stream(
    text: Annotated[str | None, Form()] = None,
    client_id: Annotated[str | None, Form()] = None,
    store_text: Annotated[bool, Form()] = False,
    money_already_lost: Annotated[bool, Form()] = False,
    lang: Annotated[str | None, Form()] = None,
    image: Annotated[UploadFile | None, File()] = None,
) -> StreamingResponse:
    hint = _language_hint(lang)
    kind, image_bytes, image_mime_type = await _read_input(text, image)
    graph_input = _graph_input(kind, text, image_bytes, image_mime_type, money_already_lost, hint)
    # Everything that must outlive the request handler is captured here: the
    # generator below runs after this function has returned.
    checks = list(app.state.active_agents)
    graph = app.state.graph
    rules_graph = app.state.rules_graph
    sessionmaker = app.state.sessionmaker
    raw_text = text if (store_text and kind == "text") else None

    async def events() -> AsyncIterator[bytes]:
        start = time.perf_counter()
        yield _event({"event": "started", "checks": checks})
        try:
            # Early, unsoftenable verdict: text only (an image has to be OCR'd
            # first, which is the slow part), and only if a critical rule fired.
            if kind == "text" and rules_graph is not None:
                early = await rules_graph.ainvoke(graph_input)
                if early["verdict"]["driver"] == "rules":
                    yield _event({"event": "provisional", "result": early["response"]})

            result: dict[str, Any] = {"findings": []}
            async for chunk in graph.astream(graph_input, stream_mode="updates"):
                for update in chunk.values():
                    if not isinstance(update, dict):
                        continue
                    for finding in update.get("findings", []):
                        result["findings"].append(finding)
                        yield _event({"event": "check_done", "name": finding.agent, "status": _check_status(finding)})
                    for key in ("case_id", "trace_id", "verdict", "response", "language"):
                        if key in update:
                            result[key] = update[key]

            async with sessionmaker() as session:
                persisted = await _persist(
                    session,
                    result=result,
                    kind=kind,
                    client_id=client_id,
                    raw_text=raw_text,
                    latency_ms=int((time.perf_counter() - start) * 1000),
                )
            yield _event({"event": "final", "result": persisted.model_dump()})
        except Exception:  # noqa: BLE001 -- a stream that already started can't become a 500; say it plainly instead
            yield _event({"event": "error", "detail": _STREAM_ERROR_DETAIL})

    return StreamingResponse(events(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})
