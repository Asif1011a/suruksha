"""corpus_chunks for the M6 verification agent's RAG corpus

Revision ID: 0002_corpus_chunks
Revises: 0001_initial_schema
Create Date: 2026-11-20

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from core.memory.models import EMBEDDING_DIM, EmbeddingType

# revision identifiers, used by Alembic.
revision: str = "0002_corpus_chunks"
down_revision: str | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"
    if is_pg:
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "corpus_chunks",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("source", sa.String(length=256), nullable=False),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("embedding", EmbeddingType(EMBEDDING_DIM), nullable=False),
    )
    op.create_index("ix_corpus_chunks_source", "corpus_chunks", ["source"])
    if is_pg:
        # Approximate-NN index; SQLite has no pgvector, retrieval there is
        # brute-force (core/rag/retrieve.py).
        op.execute("CREATE INDEX ix_corpus_chunks_embedding ON corpus_chunks USING hnsw (embedding vector_cosine_ops)")


def downgrade() -> None:
    op.drop_table("corpus_chunks")
