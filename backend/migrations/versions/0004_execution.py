"""payment execution: attempts on a rail, received webhooks, settled/failed states.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)
OLD_STATES = "'blocked','pending_approval','authorized','rejected','expired','executing'"
NEW_STATES = OLD_STATES + ",'settled','failed'"


def upgrade() -> None:
    op.drop_constraint("ck_payment_requests_state", "payment_requests", type_="check")
    op.create_check_constraint(
        "ck_payment_requests_state", "payment_requests", f"state IN ({NEW_STATES})"
    )

    op.create_table(
        "payment_attempts",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column(
            "payment_request_id",
            sa.BigInteger,
            sa.ForeignKey("payment_requests.id"),
            nullable=False,
            unique=True,
        ),
        sa.Column("rail", sa.Text, nullable=False),
        sa.Column("idempotency_key", sa.Text, nullable=False, unique=True),
        sa.Column("provider_ref", sa.Text),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("last_error", sa.Text),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("updated_at", TS, nullable=False),
        sa.Column("submitted_at", TS),
        sa.CheckConstraint(
            "status IN ('created','submitted','succeeded','failed')",
            name="ck_payment_attempts_status",
        ),
    )
    # The reconciler looks for attempts that have been quiet for too long.
    op.create_index(
        "ix_payment_attempts_status_updated", "payment_attempts", ["status", "updated_at"]
    )

    op.create_table(
        "webhook_events",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("rail", sa.Text, nullable=False),
        sa.Column("event_id", sa.Text, nullable=False),
        sa.Column("event_type", sa.Text, nullable=False),
        sa.Column("payment_request_id", sa.BigInteger),
        sa.Column("payload", JSONB, nullable=False),
        sa.Column("received_at", TS, nullable=False),
        sa.Column("outcome", sa.Text),
        sa.Column("note", sa.Text),
        sa.UniqueConstraint("rail", "event_id", name="uq_webhook_events_rail_event"),
        sa.CheckConstraint(
            "outcome IN ('applied','no_change','anomaly','unknown_payment')",
            name="ck_webhook_events_outcome",
        ),
    )
    op.create_index(
        "ix_webhook_events_payment_request_id", "webhook_events", ["payment_request_id"]
    )


def downgrade() -> None:
    op.drop_table("webhook_events")
    op.drop_table("payment_attempts")
    op.drop_constraint("ck_payment_requests_state", "payment_requests", type_="check")
    op.create_check_constraint(
        "ck_payment_requests_state", "payment_requests", f"state IN ({OLD_STATES})"
    )
