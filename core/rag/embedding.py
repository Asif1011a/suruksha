"""Embedding provider seam for the RAG pipeline. Domain-agnostic.

An `Embedder` is an async callable `(texts, task_type) -> vectors`, injected
into ingestion and retrieval so tests can pass a deterministic fake and CI
never needs a key. The default talks to Gemini via google-genai and is
configured by the same env vars as the rest of the model stack, plus
EMBEDDING_MODEL_NAME -- which has no default on purpose: an unset embedding
model must fail loudly rather than silently produce an empty/garbage index.
"""
from __future__ import annotations

import os
from collections.abc import Awaitable, Callable

from core.memory.models import EMBEDDING_DIM

Embedder = Callable[[list[str], str], Awaitable[list[list[float]]]]

TASK_DOCUMENT = "RETRIEVAL_DOCUMENT"
TASK_QUERY = "RETRIEVAL_QUERY"


class EmbeddingConfigError(RuntimeError):
    """Embedding is not configured (EMBEDDING_MODEL_NAME / MODEL_API_KEY unset)."""


def embedding_model_name() -> str | None:
    # `or None`, not .get(k, default): .env.example ships a present-but-blank
    # line (see docs/BUGS_FOUND.md bug 9) -- blank must mean "not configured".
    return os.environ.get("EMBEDDING_MODEL_NAME") or None


def embedding_configured() -> bool:
    return bool(embedding_model_name()) and bool(os.environ.get("MODEL_API_KEY"))


async def default_embedder(texts: list[str], task_type: str) -> list[list[float]]:
    model = embedding_model_name()
    if not model:
        raise EmbeddingConfigError(
            "EMBEDDING_MODEL_NAME is not set -- refusing to build or query an index without an embedding model "
            "(e.g. EMBEDDING_MODEL_NAME=gemini-embedding-001 in .env)"
        )
    api_key = os.environ.get("MODEL_API_KEY")
    if not api_key:
        raise EmbeddingConfigError("MODEL_API_KEY is not set")
    provider = os.environ.get("MODEL_PROVIDER") or "gemini"
    if provider != "gemini":
        raise EmbeddingConfigError(f"unsupported MODEL_PROVIDER for embeddings: {provider!r}")

    from google import genai  # lazy: only needed on the real call path
    from google.genai import types

    client = genai.Client(api_key=api_key)
    response = await client.aio.models.embed_content(
        model=model,
        contents=list(texts),
        config=types.EmbedContentConfig(task_type=task_type, output_dimensionality=EMBEDDING_DIM),
    )
    vectors = [list(e.values or []) for e in (response.embeddings or [])]
    if len(vectors) != len(texts):
        raise RuntimeError(f"embedding API returned {len(vectors)} vectors for {len(texts)} texts")
    return vectors
