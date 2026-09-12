"""Framework test catalog and per-session test outcomes.

The published WSTG is materialised as reference data (``framework_tests``) so a
testing plan can commit to executing every in-scope test and every result is
noted against a fixed row (``test_outcomes``).

Revision ID: 0005
Revises: 0004
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None


def upgrade() -> None:
    op.create_table(
        "framework_tests",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("framework", sa.Text(), nullable=False),
        sa.Column("version", sa.Text(), nullable=False),
        sa.Column("test_ref", sa.Text(), nullable=False),
        sa.Column("category_code", sa.Text(), nullable=False),
        sa.Column("category", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("objective", sa.Text(), nullable=False, server_default=""),
        sa.Column("tier", sa.Text(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("procedure", sa.Text(), nullable=False, server_default=""),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("framework", "version", "test_ref", name="uq_framework_tests_ref"),
    )
    op.create_index("ix_framework_tests_tier", "framework_tests", ["framework", "version", "tier"])

    op.create_table(
        "test_outcomes",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("test_ref", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="pending"),
        sa.Column("notes", sa.Text(), nullable=False, server_default=""),
        sa.Column("evidence_id", sa.BigInteger(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["session_id"], ["sessions.id"]),
        sa.ForeignKeyConstraint(["evidence_id"], ["evidence_records.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("session_id", "test_ref", name="uq_test_outcomes_session_ref"),
    )
    op.create_index("ix_test_outcomes_session_id", "test_outcomes", ["session_id"])


def downgrade() -> None:
    op.drop_index("ix_test_outcomes_session_id", table_name="test_outcomes")
    op.drop_table("test_outcomes")
    op.drop_index("ix_framework_tests_tier", table_name="framework_tests")
    op.drop_table("framework_tests")
