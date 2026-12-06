"""ledger: users, accounts, journal_entries, postings, daily_anchors + DB-level guards.

Guards enforced by Postgres itself (so a bug in Python or hand-typed SQL can't bypass them):
* every journal entry balances and has >= 2 postings (deferred constraint trigger, at COMMIT)
* ledger tables are append-only: UPDATE / DELETE / TRUNCATE raise an error
* posting amounts are positive integers (BIGINT + CHECK)

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APPEND_ONLY_TABLES = ("accounts", "journal_entries", "postings", "daily_anchors")

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("created_at", TS, nullable=False, server_default=sa.func.now()),
    )

    op.create_table(
        "accounts",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("user_id", sa.BigInteger, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("code", sa.Text, nullable=False),
        sa.Column("type", sa.Text, nullable=False),
        sa.Column("created_at", TS, nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("user_id", "code", name="uq_accounts_user_code"),
        sa.CheckConstraint(
            "type IN ('asset','liability','equity','expense','income')", name="ck_accounts_type"
        ),
    )
    op.create_index("ix_accounts_user_id", "accounts", ["user_id"])

    op.create_table(
        "journal_entries",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("seq", sa.BigInteger, nullable=False, unique=True),
        sa.Column("idempotency_key", sa.Text, nullable=False, unique=True),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column(
            "reverses_entry_id",
            sa.BigInteger,
            sa.ForeignKey("journal_entries.id"),
            nullable=True,
            unique=True,
        ),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("prev_hash", sa.String(64), nullable=False),
        sa.Column("entry_hash", sa.String(64), nullable=False, unique=True),
        sa.CheckConstraint("seq >= 1", name="ck_journal_entries_seq_positive"),
        sa.CheckConstraint(
            "kind IN ('funding','hold','settle','release','reversal')",
            name="ck_journal_entries_kind",
        ),
    )

    op.create_table(
        "postings",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column(
            "journal_entry_id",
            sa.BigInteger,
            sa.ForeignKey("journal_entries.id"),
            nullable=False,
        ),
        sa.Column("account_id", sa.BigInteger, sa.ForeignKey("accounts.id"), nullable=False),
        sa.Column("amount_paise", sa.BigInteger, nullable=False),
        sa.Column("direction", sa.Text, nullable=False),
        sa.CheckConstraint("amount_paise > 0", name="ck_postings_amount_positive"),
        sa.CheckConstraint("direction IN ('debit','credit')", name="ck_postings_direction"),
    )
    op.create_index("ix_postings_journal_entry_id", "postings", ["journal_entry_id"])
    op.create_index("ix_postings_account_id", "postings", ["account_id"])

    op.create_table(
        "daily_anchors",
        sa.Column("anchor_date", sa.Date, primary_key=True),
        sa.Column("last_seq", sa.BigInteger, nullable=False),
        sa.Column("root_hash", sa.String(64), nullable=False),
        sa.Column("created_at", TS, nullable=False, server_default=sa.func.now()),
    )

    # --- Guard 1: every journal entry balances (checked at COMMIT) -------------------
    # DEFERRABLE INITIALLY DEFERRED: the check waits until COMMIT, because an entry and its
    # postings are inserted as separate rows. Mid-transaction the entry is "incomplete"
    # and that's fine. At COMMIT it must balance or the whole transaction is rejected.
    op.execute(
        """
        CREATE FUNCTION ledger_check_entry_balanced() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
            v_entry_id bigint;
            v_count    integer;
            v_debits   numeric;
            v_credits  numeric;
        BEGIN
            IF TG_TABLE_NAME = 'journal_entries' THEN
                v_entry_id := NEW.id;
            ELSE
                v_entry_id := NEW.journal_entry_id;
            END IF;

            SELECT count(*),
                   coalesce(sum(amount_paise) FILTER (WHERE direction = 'debit'), 0),
                   coalesce(sum(amount_paise) FILTER (WHERE direction = 'credit'), 0)
              INTO v_count, v_debits, v_credits
              FROM postings
             WHERE journal_entry_id = v_entry_id;

            IF v_count < 2 THEN
                RAISE EXCEPTION 'journal entry % has % posting(s); at least 2 are required',
                    v_entry_id, v_count;
            END IF;
            IF v_debits <> v_credits THEN
                RAISE EXCEPTION 'journal entry % is unbalanced: debits % <> credits %',
                    v_entry_id, v_debits, v_credits;
            END IF;
            RETURN NULL;
        END;
        $$;
        """
    )
    for table in ("journal_entries", "postings"):
        op.execute(
            f"""
            CREATE CONSTRAINT TRIGGER {table}_must_balance
            AFTER INSERT ON {table}
            DEFERRABLE INITIALLY DEFERRED
            FOR EACH ROW EXECUTE FUNCTION ledger_check_entry_balanced();
            """
        )

    # --- Guard 2: append-only -------------------------------------------------------
    op.execute(
        """
        CREATE FUNCTION ledger_forbid_modification() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'ledger table "%" is append-only: % is not allowed '
                            '(fix mistakes with a reversing entry)', TG_TABLE_NAME, TG_OP;
        END;
        $$;
        """
    )
    for table in APPEND_ONLY_TABLES:
        op.execute(
            f"""
            CREATE TRIGGER {table}_no_update_delete
            BEFORE UPDATE OR DELETE ON {table}
            FOR EACH ROW EXECUTE FUNCTION ledger_forbid_modification();
            """
        )
        op.execute(
            f"""
            CREATE TRIGGER {table}_no_truncate
            BEFORE TRUNCATE ON {table}
            FOR EACH STATEMENT EXECUTE FUNCTION ledger_forbid_modification();
            """
        )


def downgrade() -> None:
    op.drop_table("daily_anchors")
    op.drop_table("postings")
    op.drop_table("journal_entries")
    op.drop_table("accounts")
    op.drop_table("users")
    op.execute("DROP FUNCTION ledger_forbid_modification()")
    op.execute("DROP FUNCTION ledger_check_entry_balanced()")
