"""predictor: per-agent auto-approve settings; facts + model version logged on approvals.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-10
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # No row = off. The owner opts in per agent; the database also refuses nonsense values,
    # so a bad write from anywhere can't turn on a looser setting than the API allows.
    op.execute(
        """
        CREATE TABLE auto_approve_settings (
            agent_id    bigint PRIMARY KEY REFERENCES agents(id),
            mode        text NOT NULL CHECK (mode IN ('off','shadow','auto')),
            threshold   double precision NOT NULL CHECK (threshold >= 0.5 AND threshold < 1),
            cap_paise   bigint NOT NULL CHECK (cap_paise > 0),
            updated_at  timestamptz NOT NULL
        )
        """
    )
    # model_score already exists (reserved in 0003). model_facts: what the predictor knew,
    # stored for every payment that needed approval (even with the predictor off), so real
    # decisions can become training data later with exactly the facts known at the time.
    op.execute("ALTER TABLE approvals ADD COLUMN model_version text")
    op.execute("ALTER TABLE approvals ADD COLUMN model_facts jsonb")
    op.execute(
        "ALTER TABLE approvals ADD CONSTRAINT approvals_decided_by_check "
        "CHECK (decided_by IS NULL OR decided_by IN ('user','model','system'))"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE approvals DROP CONSTRAINT approvals_decided_by_check")
    op.execute("ALTER TABLE approvals DROP COLUMN model_facts")
    op.execute("ALTER TABLE approvals DROP COLUMN model_version")
    op.execute("DROP TABLE auto_approve_settings")
