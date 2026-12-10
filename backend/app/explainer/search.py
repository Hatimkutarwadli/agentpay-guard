"""Hybrid search over doc_chunks: keyword (Postgres full-text) + meaning (pgvector), fused.

Why both (decision C, DESIGN D7.3):
  - Keyword search is exact. "T + 1 day", "AFA", "NACH", a merchant's name: rare, precise
    terms that embeddings blur together.
  - Vector search matches meaning. "my money got stuck" finds "account debited but the
    beneficiary account is not credited" though they share almost no words.

The two scores aren't on the same scale (ts_rank vs cosine), so we don't add them. Reciprocal
Rank Fusion uses only each chunk's RANK in each list:  score = Σ 1 / (60 + rank).  A chunk near
the top of either list scores well; one near the top of both scores best. 60 is the constant
from the original RRF paper (Cormack et al., 2009); it stops rank 1 from dominating.
"""

import re
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.explainer.embed import Embedder, to_pgvector

RRF_K = 60
_COLUMNS = "id, doc_slug, source_type, title, issuer, url, doc_date, merchant, section, body"


@dataclass
class Candidate:
    id: str
    doc_slug: str
    source_type: str
    title: str
    issuer: str
    url: str | None
    doc_date: date | None
    merchant: str | None
    section: str
    body: str
    keyword_rank: int | None = None  # 1 = best; None = not in that list
    vector_rank: int | None = None
    vector_sim: float | None = None  # cosine similarity, -1..1
    fused: float = 0.0
    extra: dict = field(default_factory=dict)


def _or_query(question: str) -> str:
    """'why was my UPI refund late?' → 'why | was | my | upi | refund | late'.
    Only [a-z0-9] words reach to_tsquery, so the user's text can't inject tsquery syntax.
    OR, not AND: a question has words the passage doesn't ("why", "my")."""
    words = re.findall(r"[a-z0-9]+", question.lower())
    return " | ".join(dict.fromkeys(w for w in words if len(w) > 1))


async def keyword_search(session: AsyncSession, question: str, k: int) -> list[Candidate]:
    q = _or_query(question)
    if not q:
        return []
    rows = await session.execute(
        text(
            f"""
            SELECT {_COLUMNS}, ts_rank_cd(tsv, query) AS score
            FROM doc_chunks, to_tsquery('english', :q) AS query
            WHERE tsv @@ query
            ORDER BY score DESC, id
            LIMIT :k
            """
        ),
        {"q": q, "k": k},
    )
    out = []
    for rank, row in enumerate(rows.mappings(), start=1):
        c = Candidate(**{k_: row[k_] for k_ in _COLUMNS.split(", ")})
        c.keyword_rank = rank
        out.append(c)
    return out


async def vector_search(session: AsyncSession, qvec: list[float], k: int) -> list[Candidate]:
    rows = await session.execute(
        text(
            f"""
            SELECT {_COLUMNS}, 1 - (embedding <=> CAST(:q AS vector)) AS sim
            FROM doc_chunks
            ORDER BY embedding <=> CAST(:q AS vector), id
            LIMIT :k
            """
        ),
        {"q": to_pgvector(qvec), "k": k},
    )
    out = []
    for rank, row in enumerate(rows.mappings(), start=1):
        c = Candidate(**{k_: row[k_] for k_ in _COLUMNS.split(", ")})
        c.vector_rank, c.vector_sim = rank, float(row["sim"])
        out.append(c)
    return out


def rrf(keyword: list[Candidate], vector: list[Candidate]) -> list[Candidate]:
    """Merge two ranked lists by Reciprocal Rank Fusion. Ties break on id (deterministic)."""
    merged: dict[str, Candidate] = {}
    for c in keyword:
        merged[c.id] = c
    for c in vector:
        if c.id in merged:
            merged[c.id].vector_rank, merged[c.id].vector_sim = c.vector_rank, c.vector_sim
        else:
            merged[c.id] = c
    for c in merged.values():
        c.fused = sum(1 / (RRF_K + r) for r in (c.keyword_rank, c.vector_rank) if r is not None)
    return sorted(merged.values(), key=lambda c: (-c.fused, c.id))


async def hybrid_search(
    session: AsyncSession, embedder: Embedder, question: str, k: int = 20
) -> list[Candidate]:
    (qvec,) = await embedder.embed([question], "query")
    keyword = await keyword_search(session, question, k)
    vector = await vector_search(session, qvec, k)
    return rrf(keyword, vector)[:k]
