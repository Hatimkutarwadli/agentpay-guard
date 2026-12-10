"""`make ingest`: load backend/corpus, chunk it, embed what changed, and sync doc_chunks.

Safe to re-run. A chunk whose content hash is already in the table reuses the stored vector,
so a second run calls the embedding API zero times, and editing one section re-embeds only
that section. Chunks that no longer exist in the corpus are deleted.

    uv run python -m app.explainer.ingest
"""

import asyncio
from dataclasses import dataclass

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.explainer.corpus import Chunk, load_corpus
from app.explainer.embed import Embedder, GeminiEmbedder, to_pgvector


@dataclass
class IngestReport:
    chunks: int
    embedded: int
    reused: int
    deleted: int


async def ingest(session: AsyncSession, embedder: Embedder, chunks: list[Chunk]) -> IngestReport:
    rows = (
        await session.execute(text("SELECT id, content_hash, embedding::text FROM doc_chunks"))
    ).all()
    by_hash = {h: vec for _, h, vec in rows}
    todo = [c for c in chunks if c.content_hash not in by_hash]
    if todo:
        vectors = await embedder.embed([c.embed_text() for c in todo], "document")
        by_hash.update({c.content_hash: to_pgvector(v) for c, v in zip(todo, vectors, strict=True)})

    for c in chunks:
        await session.execute(
            text(
                """
                INSERT INTO doc_chunks (id, doc_slug, source_type, title, issuer, url, doc_date,
                                        merchant, section, body, content_hash, embedding)
                VALUES (:id, :slug, :type, :title, :issuer, :url, :date, :merchant, :section,
                        :body, :hash, CAST(:embedding AS vector))
                ON CONFLICT (id) DO UPDATE SET
                    doc_slug = EXCLUDED.doc_slug, source_type = EXCLUDED.source_type,
                    title = EXCLUDED.title, issuer = EXCLUDED.issuer, url = EXCLUDED.url,
                    doc_date = EXCLUDED.doc_date, merchant = EXCLUDED.merchant,
                    section = EXCLUDED.section, body = EXCLUDED.body,
                    content_hash = EXCLUDED.content_hash, embedding = EXCLUDED.embedding,
                    updated_at = now()
                WHERE doc_chunks.content_hash IS DISTINCT FROM EXCLUDED.content_hash
                   OR doc_chunks.url IS DISTINCT FROM EXCLUDED.url
                   OR doc_chunks.doc_date IS DISTINCT FROM EXCLUDED.doc_date
                """
            ),
            {
                "id": c.id,
                "slug": c.doc.slug,
                "type": c.doc.source_type,
                "title": c.doc.title,
                "issuer": c.doc.issuer,
                "url": c.doc.url,
                "date": c.doc.doc_date,
                "merchant": c.doc.merchant,
                "section": c.section,
                "body": c.body,
                "hash": c.content_hash,
                "embedding": by_hash[c.content_hash],
            },
        )
    keep = [c.id for c in chunks]
    deleted = await session.execute(
        text("DELETE FROM doc_chunks WHERE NOT (id = ANY(:keep))"), {"keep": keep}
    )
    await session.commit()
    return IngestReport(
        chunks=len(chunks),
        embedded=len(todo),
        reused=len(chunks) - len(todo),
        deleted=deleted.rowcount or 0,
    )


async def main() -> None:
    from app.config import Settings
    from app.db import make_engine, make_sessionmaker

    settings = Settings()
    if not settings.gemini_api_key:
        raise SystemExit("GEMINI_API_KEY is not set in .env")
    engine = make_engine(settings.database_url)
    try:
        async with httpx.AsyncClient(timeout=settings.gemini_timeout_s) as http:
            embedder = GeminiEmbedder(
                http,
                settings.gemini_api_key,
                settings.gemini_embedding_model,
                settings.embedding_dim,
                settings.gemini_base_url,
            )
            async with make_sessionmaker(engine)() as session:
                report = await ingest(session, embedder, load_corpus())
        print(
            f"{report.chunks} chunks: {report.embedded} embedded, {report.reused} reused, "
            f"{report.deleted} deleted"
        )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
