"""core/rag: chunking, idempotent ingestion, retrieval with a relevance floor,
URL vetting, and the loud-failure config paths. Mocked embeddings throughout --
no key, no network, no quota.
"""
from __future__ import annotations

import itertools
from pathlib import Path

import pytest
from conftest import hash_embedder, hash_vector, make_test_sessionmaker
from sqlalchemy import func, select

from core.memory.models import EMBEDDING_DIM, CorpusChunk
from core.rag import embedding as embedding_module
from core.rag.embedding import (
    EmbeddingConfigError,
    default_embedder,
    embedding_configured,
)
from core.rag.ingest import (
    IngestError,
    chunk_text,
    discover_documents,
    ingest_directory,
    parse_document,
    validate_corpus_url,
)
from core.rag.retrieve import corpus_size, corpus_urls, cosine, retrieve
from suraksha import cli

# --- chunking -----------------------------------------------------------------


def test_chunk_text_splits_on_paragraphs_never_mid_sentence() -> None:
    body = "First paragraph here.\n\nSecond paragraph here.\n\nThird paragraph here."
    chunks = chunk_text(body, max_chars=30, overlap_sentences=0)
    assert chunks == ["First paragraph here.", "Second paragraph here.", "Third paragraph here."]


def test_chunk_text_carries_the_heading_as_context() -> None:
    chunks = chunk_text("# UPI PIN\n\nA PIN is only for sending money.")
    assert chunks == ["UPI PIN\n\nA PIN is only for sending money."]


def test_chunk_text_splits_a_long_paragraph_by_sentence_with_overlap() -> None:
    sentences = [f"Sentence number {i} is here." for i in range(8)]
    chunks = chunk_text(" ".join(sentences), max_chars=70, overlap_sentences=1)
    assert len(chunks) > 1
    for chunk in chunks:
        assert chunk.endswith(".")  # never cut mid-sentence
    # Consecutive chunks share their boundary sentence.
    for prev, nxt in itertools.pairwise(chunks):
        assert prev.split(". ")[-1].rstrip(".") in nxt


def test_chunk_text_empty_body_yields_no_chunks() -> None:
    assert chunk_text("   \n\n  ") == []


# --- document parsing / discovery ------------------------------------------------


def test_parse_document_reads_front_matter(tmp_path: Path) -> None:
    f = tmp_path / "a.md"
    f.write_text("---\nsource: RBI thing\nurl: https://rbi.org.in/x\n---\nBody.", encoding="utf-8")
    doc = parse_document(f)
    assert (doc.source, doc.url, doc.body) == ("RBI thing", "https://rbi.org.in/x", "Body.")


def test_parse_document_defaults_source_to_file_name_and_url_to_none(tmp_path: Path) -> None:
    f = tmp_path / "notes.txt"
    f.write_text("Just text.", encoding="utf-8")
    doc = parse_document(f)
    assert (doc.source, doc.url) == ("notes", None)


def test_discover_documents_skips_readme_and_other_extensions(tmp_path: Path) -> None:
    for name in ("a.md", "b.txt", "README.md", "readme.txt", "c.pdf"):
        (tmp_path / name).write_text("x", encoding="utf-8")
    assert [p.name for p in discover_documents(tmp_path)] == ["a.md", "b.txt"]


# --- URL vetting ----------------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    ["http://rbi.org.in/x", "https://user:pw@rbi.org.in/x", "javascript:alert(1)", "https:///nohost", "https://a b.in/x"],
)
def test_validate_corpus_url_rejects_unsafe_urls(bad: str) -> None:
    with pytest.raises(IngestError):
        validate_corpus_url(bad, "doc.md")


def test_validate_corpus_url_accepts_a_plain_https_url() -> None:
    validate_corpus_url("https://www.rbi.org.in/Scripts/x.aspx?id=1", "doc.md")


@pytest.mark.asyncio
async def test_ingest_refuses_a_document_with_a_bad_url_and_writes_nothing(tmp_path: Path) -> None:
    (tmp_path / "bad.md").write_text("---\nsource: Bad\nurl: http://evil.example/x\n---\nSome text.", encoding="utf-8")
    sm = await make_test_sessionmaker()
    with pytest.raises(IngestError):
        await ingest_directory(tmp_path, sm, hash_embedder)
    assert await corpus_size(sm) == 0


# --- ingestion ------------------------------------------------------------------


def _write(tmp_path: Path, name: str, source: str, body: str, url: str | None = None) -> None:
    head = f"---\nsource: {source}\n" + (f"url: {url}\n" if url else "") + "---\n"
    (tmp_path / name).write_text(head + body, encoding="utf-8")


@pytest.mark.asyncio
async def test_ingest_is_idempotent_reingesting_replaces_not_duplicates(tmp_path: Path) -> None:
    _write(tmp_path, "a.md", "Doc A", "Alpha beta gamma.\n\nDelta epsilon zeta.")
    sm = await make_test_sessionmaker()

    first = await ingest_directory(tmp_path, sm, hash_embedder)
    second = await ingest_directory(tmp_path, sm, hash_embedder)

    assert first.chunks == second.chunks
    assert await corpus_size(sm) == first.chunks  # not doubled


@pytest.mark.asyncio
async def test_reingesting_a_changed_document_replaces_its_old_chunks(tmp_path: Path) -> None:
    _write(tmp_path, "a.md", "Doc A", "Original text about apples.")
    sm = await make_test_sessionmaker()
    await ingest_directory(tmp_path, sm, hash_embedder)

    _write(tmp_path, "a.md", "Doc A", "Completely new text about oranges.")
    await ingest_directory(tmp_path, sm, hash_embedder)

    async with sm() as session:
        texts = [c.text for c in (await session.execute(select(CorpusChunk))).scalars()]
    assert texts == ["Completely new text about oranges."]


@pytest.mark.asyncio
async def test_a_failing_embedder_leaves_the_existing_index_untouched(tmp_path: Path) -> None:
    _write(tmp_path, "a.md", "Doc A", "Good original text.")
    sm = await make_test_sessionmaker()
    await ingest_directory(tmp_path, sm, hash_embedder)

    async def boom(texts: list[str], task_type: str) -> list[list[float]]:
        raise RuntimeError("embedding API down")

    _write(tmp_path, "a.md", "Doc A", "Replacement text that never lands.")
    with pytest.raises(RuntimeError):
        await ingest_directory(tmp_path, sm, boom)

    async with sm() as session:
        texts = [c.text for c in (await session.execute(select(CorpusChunk))).scalars()]
    assert texts == ["Good original text."]  # embedding happens before anything is deleted


@pytest.mark.asyncio
async def test_wrong_dimension_vectors_are_refused_not_written(tmp_path: Path) -> None:
    _write(tmp_path, "a.md", "Doc A", "Some text.")
    sm = await make_test_sessionmaker()

    async def short(texts: list[str], task_type: str) -> list[list[float]]:
        return [[0.1, 0.2] for _ in texts]

    with pytest.raises(IngestError, match="wrong shape"):
        await ingest_directory(tmp_path, sm, short)
    assert await corpus_size(sm) == 0


@pytest.mark.asyncio
async def test_ingest_with_no_documents_fails_loudly(tmp_path: Path) -> None:
    sm = await make_test_sessionmaker()
    with pytest.raises(IngestError, match="no .md/.txt documents"):
        await ingest_directory(tmp_path, sm, hash_embedder)


@pytest.mark.asyncio
async def test_ingest_reports_progress(tmp_path: Path) -> None:
    _write(tmp_path, "a.md", "Doc A", "Some text.")
    sm = await make_test_sessionmaker()
    seen: list[str] = []
    await ingest_directory(tmp_path, sm, hash_embedder, progress=seen.append)
    assert any("a.md" in line for line in seen) and seen[-1].startswith("done:")


# --- retrieval ------------------------------------------------------------------


async def _seeded(tmp_path: Path):  # type: ignore[no-untyped-def]
    _write(tmp_path, "pin.md", "PIN doc", "upi pin never needed to receive money refund", url="https://example.org/pin")
    _write(tmp_path, "arrest.md", "Arrest doc", "police court arrest phone call settlement fine warrant")
    sm = await make_test_sessionmaker()
    await ingest_directory(tmp_path, sm, hash_embedder)
    return sm


@pytest.mark.asyncio
async def test_retrieve_ranks_the_relevant_chunk_first(tmp_path: Path) -> None:
    sm = await _seeded(tmp_path)
    hits = await retrieve(sm, hash_vector("enter your upi pin to receive a refund"), k=2, min_score=0.0)
    assert hits[0].source == "PIN doc"
    assert hits[0].url == "https://example.org/pin"
    assert hits[0].score > hits[1].score


@pytest.mark.asyncio
async def test_retrieve_applies_the_relevance_floor_returning_nothing_over_the_least_bad(tmp_path: Path) -> None:
    sm = await _seeded(tmp_path)
    # Shares no words with either document: the least-bad chunk must NOT come back.
    assert await retrieve(sm, hash_vector("quarterly fruit harvest statistics"), k=4, min_score=0.5) == []


@pytest.mark.asyncio
async def test_retrieve_respects_k(tmp_path: Path) -> None:
    sm = await _seeded(tmp_path)
    assert len(await retrieve(sm, hash_vector("upi pin police"), k=1, min_score=0.0)) == 1


@pytest.mark.asyncio
async def test_corpus_size_and_urls(tmp_path: Path) -> None:
    sm = await _seeded(tmp_path)
    assert await corpus_size(sm) == 2
    assert await corpus_urls(sm) == {"https://example.org/pin"}  # None urls are not allowlisted


def test_cosine_handles_zero_vectors_and_orthogonality() -> None:
    assert cosine([0.0, 0.0], [1.0, 1.0]) == 0.0
    assert cosine([1.0, 0.0], [0.0, 1.0]) == 0.0
    assert cosine([1.0, 2.0], [2.0, 4.0]) == pytest.approx(1.0)


@pytest.mark.asyncio
async def test_sqlite_stores_embeddings_as_a_plain_list_round_trip(tmp_path: Path) -> None:
    _write(tmp_path, "a.md", "A", "words here")
    sm = await make_test_sessionmaker()
    await ingest_directory(tmp_path, sm, hash_embedder)
    async with sm() as session:
        chunk = (await session.execute(select(CorpusChunk))).scalars().one()
    assert len(chunk.embedding) == EMBEDDING_DIM
    assert (await _count(sm)) == 1


async def _count(sm) -> int:  # type: ignore[no-untyped-def]
    async with sm() as session:
        return int((await session.execute(select(func.count()).select_from(CorpusChunk))).scalar_one())


# --- config: fail loudly, never silently --------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [None, ""])
async def test_default_embedder_fails_loudly_when_no_embedding_model_is_set(monkeypatch, value) -> None:
    # A present-but-blank EMBEDDING_MODEL_NAME (what .env.example ships) is "unset".
    monkeypatch.setenv("MODEL_API_KEY", "k")
    if value is None:
        monkeypatch.delenv("EMBEDDING_MODEL_NAME", raising=False)
    else:
        monkeypatch.setenv("EMBEDDING_MODEL_NAME", value)
    with pytest.raises(EmbeddingConfigError, match="EMBEDDING_MODEL_NAME"):
        await default_embedder(["x"], "RETRIEVAL_DOCUMENT")


@pytest.mark.asyncio
async def test_default_embedder_fails_loudly_without_an_api_key(monkeypatch) -> None:
    monkeypatch.setenv("EMBEDDING_MODEL_NAME", "some-embedding-model")
    monkeypatch.delenv("MODEL_API_KEY", raising=False)
    with pytest.raises(EmbeddingConfigError, match="MODEL_API_KEY"):
        await default_embedder(["x"], "RETRIEVAL_DOCUMENT")


def test_embedding_configured_needs_both_a_model_and_a_key(monkeypatch) -> None:
    monkeypatch.setenv("EMBEDDING_MODEL_NAME", "m")
    monkeypatch.setenv("MODEL_API_KEY", "k")
    assert embedding_configured() is True
    monkeypatch.setenv("EMBEDDING_MODEL_NAME", "")
    assert embedding_configured() is False
    assert embedding_module.embedding_model_name() is None


def test_ingest_cli_exits_nonzero_and_writes_no_index_without_an_embedding_model(monkeypatch, tmp_path: Path, capsys) -> None:
    db = tmp_path / "cli.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db.as_posix()}")
    monkeypatch.delenv("EMBEDDING_MODEL_NAME", raising=False)
    monkeypatch.setenv("MODEL_API_KEY", "k")
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    _write(corpus, "a.md", "A", "Some text.")

    assert cli.main(["ingest", str(corpus)]) == 1
    assert "EMBEDDING_MODEL_NAME" in capsys.readouterr().err

    import asyncio

    from core.memory.repo import make_engine, make_sessionmaker

    async def _size() -> int:
        engine = make_engine()
        try:
            return await corpus_size(make_sessionmaker(engine))
        finally:
            await engine.dispose()

    assert asyncio.run(_size()) == 0  # loud failure, not an empty-but-"successful" index
