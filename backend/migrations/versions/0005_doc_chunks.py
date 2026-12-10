"""explainer: doc_chunks for hybrid search (full-text + pgvector).

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-10
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # The pgvector image ships the extension; it only has to be switched on per database.
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    # Derived data, rebuilt from backend/corpus by `make ingest`: rows here are replaced when a
    # document changes (unlike the ledger, nothing here is a record of money).
    op.execute(
        """
        CREATE TABLE doc_chunks (
            id            text PRIMARY KEY,             -- "<doc slug>#<n>"
            doc_slug      text NOT NULL,
            source_type   text NOT NULL
                          CHECK (source_type IN ('regulation','merchant_policy','product')),
            title         text NOT NULL,
            issuer        text NOT NULL,
            url           text,
            doc_date      date,
            merchant      text,
            section       text NOT NULL,
            body          text NOT NULL,
            content_hash  text NOT NULL,                -- re-embed only when this changes
            embedding     vector(768) NOT NULL,
            tsv           tsvector GENERATED ALWAYS AS (
                              setweight(to_tsvector('english', title || ' ' || section), 'A') ||
                              setweight(to_tsvector('english', body), 'B')
                          ) STORED,
            updated_at    timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX ix_doc_chunks_tsv ON doc_chunks USING gin (tsv)")
    # HNSW: approximate nearest neighbours; cosine distance because we compare directions.
    op.execute(
        "CREATE INDEX ix_doc_chunks_embedding ON doc_chunks "
        "USING hnsw (embedding vector_cosine_ops)"
    )
    op.execute("CREATE INDEX ix_doc_chunks_doc_slug ON doc_chunks (doc_slug)")


def downgrade() -> None:
    op.execute("DROP TABLE doc_chunks")
