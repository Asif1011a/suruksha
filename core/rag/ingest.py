"""Chunk and embed a corpus directory into `corpus_chunks` (see
docs/suraksha-architecture.md §12). Domain-agnostic: takes a directory and an
embedder and knows nothing about fraud.

Documents are `.md`/`.txt` files with optional front matter:

    ---
    source: RBI Master Direction on ... (2024)
    url: https://www.rbi.org.in/...
    ---
    body text...

Without front matter, `source` defaults to the file name and `url` to None.
`README*` files are skipped (they describe the corpus, they aren't part of it).

Re-ingesting a document REPLACES its chunks (keyed on `source`), never
duplicates them; embedding happens before anything is deleted, so a failed
embedding call leaves the existing index untouched.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from core.memory.models import EMBEDDING_DIM, CorpusChunk
from core.rag.embedding import TASK_DOCUMENT, Embedder

_MAX_CHUNK_CHARS = 900
_OVERLAP_SENTENCES = 1
_EMBED_BATCH = 32
_PARA_SEP = "\n\n"
_PARAGRAPH_SPLIT = re.compile(r"\n\s*\n")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")
_FRONT_MATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.DOTALL)


class IngestError(RuntimeError):
    """Ingestion could not produce a usable index (no documents, bad vectors)."""


@dataclass
class Document:
    source: str
    url: str | None
    body: str


@dataclass
class IngestResult:
    documents: int
    chunks: int


def parse_document(path: Path) -> Document:
    raw = path.read_text(encoding="utf-8")
    meta: dict[str, str] = {}
    match = _FRONT_MATTER.match(raw)
    body = raw
    if match:
        for line in match.group(1).splitlines():
            if ":" in line:
                key, _, value = line.partition(":")
                meta[key.strip().lower()] = value.strip()
        body = raw[match.end():]
    return Document(source=meta.get("source") or path.stem, url=meta.get("url") or None, body=body.strip())


def validate_corpus_url(url: str, where: str) -> None:
    """A document header's url ends up in front of users as a citation, so it
    is checked at the door: https only, a real host, no embedded credentials,
    no whitespace/control characters. (The validator at response time then also
    requires it to be present in the corpus, so a model can't invent one.)"""
    parsed = urlparse(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or any(ch.isspace() or ord(ch) < 32 for ch in url)
        or len(url) > 2048
    ):
        raise IngestError(f"{where}: refusing url {url!r} -- must be a plain https:// URL with a host")


def _sentences(text: str) -> list[str]:
    return [s for s in _SENTENCE_SPLIT.split(text.strip()) if s]


def chunk_text(body: str, *, max_chars: int = _MAX_CHUNK_CHARS, overlap_sentences: int = _OVERLAP_SENTENCES) -> list[str]:
    """Split on semantic boundaries -- headings and paragraphs, then sentences
    for any single paragraph that is too long -- never at a fixed character
    offset mid-sentence. Consecutive chunks within a section share their last
    `overlap_sentences` sentence(s) so a claim straddling a boundary is still
    retrievable whole. A heading is carried as a prefix of its section's chunks.
    """
    chunks: list[str] = []
    heading = ""
    # Each entry is (text, separator-before-it). Sentences of one split
    # paragraph continue it with a space; separate paragraphs get a blank line.
    current: list[tuple[str, str]] = []

    def render() -> str:
        return "".join((sep if i else "") + text for i, (text, sep) in enumerate(current))

    def flush(keep_overlap: bool) -> None:
        nonlocal current
        if not current:
            return
        body_text = render()
        text = (heading + _PARA_SEP + body_text if heading else body_text).strip()
        if text:
            chunks.append(text)
        if keep_overlap and overlap_sentences > 0:
            tail = _sentences(body_text)[-overlap_sentences:]
            current = [(t, _PARA_SEP if i == 0 else " ") for i, t in enumerate(tail)]
        else:
            current = []

    def size() -> int:
        return len(heading) + len(render())

    for para in (p.strip() for p in _PARAGRAPH_SPLIT.split(body)):
        if not para:
            continue
        if para.startswith("#"):
            flush(keep_overlap=False)
            heading = para.lstrip("#").strip()
            continue
        pieces = [para] if len(para) <= max_chars else _sentences(para)
        for i, piece in enumerate(pieces):
            if current and size() + len(piece) + 1 > max_chars:
                flush(keep_overlap=True)
            current.append((piece, _PARA_SEP if i == 0 else " "))
    flush(keep_overlap=False)
    return chunks


def discover_documents(directory: Path) -> list[Path]:
    return sorted(
        p
        for p in directory.iterdir()
        if p.is_file() and p.suffix.lower() in {".md", ".txt"} and not p.name.upper().startswith("README")
    )


async def _embed_all(texts: list[str], embedder: Embedder) -> list[list[float]]:
    vectors: list[list[float]] = []
    for i in range(0, len(texts), _EMBED_BATCH):
        vectors.extend(await embedder(texts[i : i + _EMBED_BATCH], TASK_DOCUMENT))
    return vectors


async def ingest_directory(
    directory: Path,
    sessionmaker: async_sessionmaker[AsyncSession],
    embedder: Embedder,
    *,
    progress: Callable[[str], None] | None = None,
) -> IngestResult:
    say = progress or (lambda _msg: None)
    if not directory.is_dir():
        raise IngestError(f"not a directory: {directory}")
    paths = discover_documents(directory)
    if not paths:
        raise IngestError(f"no .md/.txt documents found in {directory}")

    total_chunks = 0
    for n, path in enumerate(paths, start=1):
        doc = parse_document(path)
        if doc.url:
            validate_corpus_url(doc.url, path.name)
        chunks = chunk_text(doc.body)
        if not chunks:
            say(f"[{n}/{len(paths)}] {path.name}: empty, skipped")
            continue
        say(f"[{n}/{len(paths)}] {path.name}: {len(chunks)} chunk(s), embedding...")
        vectors = await _embed_all(chunks, embedder)
        if len(vectors) != len(chunks) or any(len(v) != EMBEDDING_DIM for v in vectors):
            raise IngestError(
                f"{path.name}: embedder returned vectors of the wrong shape (need {EMBEDDING_DIM} dims) -- "
                "refusing to write a corrupt index"
            )
        async with sessionmaker() as session:
            await session.execute(delete(CorpusChunk).where(CorpusChunk.source == doc.source))
            session.add_all(
                CorpusChunk(source=doc.source, url=doc.url, text=text, embedding=vec)
                for text, vec in zip(chunks, vectors, strict=True)
            )
            await session.commit()
        total_chunks += len(chunks)
    say(f"done: {len(paths)} document(s), {total_chunks} chunk(s)")
    return IngestResult(documents=len(paths), chunks=total_chunks)
