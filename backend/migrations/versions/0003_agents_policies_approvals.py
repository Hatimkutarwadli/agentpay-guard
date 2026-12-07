"""agents, merchants, policies, payment_requests, approvals; link ledger entries to requests.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "merchants",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("category", sa.Text, nullable=False),
        sa.Column("verified", sa.Boolean, nullable=False),
        sa.Column("created_at", TS, nullable=False, server_default=sa.func.now()),
    )

    op.create_table(
        "agents",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("user_id", sa.BigInteger, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("token_prefix", sa.Text, nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("scopes", ARRAY(sa.Text), nullable=False),
        sa.Column("created_at", TS, nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", TS, nullable=False),
        sa.Column("revoked_at", TS, nullable=True),
    )
    op.create_index("ix_agents_user_id", "agents", ["user_id"])

    op.create_table(
        "policies",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("user_id", sa.BigInteger, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("agent_id", sa.BigInteger, sa.ForeignKey("agents.id"), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("source_text", sa.Text, nullable=False),
        sa.Column("compiled_json", JSONB, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("created_at", TS, nullable=False, server_default=sa.func.now()),
        sa.Column("confirmed_at", TS, nullable=True),
        sa.CheckConstraint("status IN ('draft','active','archived')", name="ck_policies_status"),
        sa.UniqueConstraint("agent_id", "version", name="uq_policies_agent_version"),
    )
    op.create_index("ix_policies_agent_id", "policies", ["agent_id"])
    # At most ONE active policy per agent, enforced by the database itself.
    op.create_index(
        "uq_policies_one_active_per_agent",
        "policies",
        ["agent_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )

    op.create_table(
        "payment_requests",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("agent_id", sa.BigInteger, sa.ForeignKey("agents.id"), nullable=False),
        sa.Column("user_id", sa.BigInteger, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("merchant_id", sa.BigInteger, nullable=False),
        sa.Column("amount_paise", sa.BigInteger, nullable=False),
        sa.Column("purpose", sa.Text, nullable=False),
        sa.Column("idempotency_key", sa.Text, nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("policy_id", sa.BigInteger, sa.ForeignKey("policies.id"), nullable=True),
        sa.Column("decision", sa.Text, nullable=False),
        sa.Column("decision_reasons", JSONB, nullable=False),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("updated_at", TS, nullable=False),
        sa.UniqueConstraint("agent_id", "idempotency_key", name="uq_payment_requests_agent_key"),
        sa.CheckConstraint("amount_paise > 0", name="ck_payment_requests_amount_positive"),
        sa.CheckConstraint(
            "decision IN ('allow','needs_approval','block')", name="ck_payment_requests_decision"
        ),
        sa.CheckConstraint(
            "state IN ('blocked','pending_approval','authorized','rejected','expired','executing')",
            name="ck_payment_requests_state",
        ),
    )
    op.create_index(
        "ix_payment_requests_agent_created", "payment_requests", ["agent_id", "created_at"]
    )

    op.create_table(
        "approvals",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column(
            "payment_request_id",
            sa.BigInteger,
            sa.ForeignKey("payment_requests.id"),
            nullable=False,
            unique=True,
        ),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("decided_by", sa.Text, nullable=True),
        sa.Column("model_score", sa.Float, nullable=True),
        sa.Column("note", sa.Text, nullable=True),
        sa.Column("created_at", TS, nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", TS, nullable=False),
        sa.Column("decided_at", TS, nullable=True),
        sa.Column("execute_before", TS, nullable=True),
        sa.CheckConstraint(
            "status IN ('pending','approved','rejected','expired','consumed')",
            name="ck_approvals_status",
        ),
    )
    op.create_index("ix_approvals_status_expires", "approvals", ["status", "expires_at"])

    # Link ledger entries (holds, releases, settles) to the payment request they belong to.
    # ADD COLUMN is DDL, not an UPDATE of existing rows, so the append-only triggers allow it.
    op.add_column(
        "journal_entries",
        sa.Column(
            "payment_request_id",
            sa.BigInteger,
            sa.ForeignKey("payment_requests.id", name="fk_journal_entries_payment_request"),
            nullable=True,
        ),
    )
    op.create_index(
        "ix_journal_entries_payment_request_id", "journal_entries", ["payment_request_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_journal_entries_payment_request_id", table_name="journal_entries")
    op.drop_constraint("fk_journal_entries_payment_request", "journal_entries", type_="foreignkey")
    op.drop_column("journal_entries", "payment_request_id")
    op.drop_table("approvals")
    op.drop_table("payment_requests")
    op.drop_table("policies")
    op.drop_table("agents")
    op.drop_table("merchants")
