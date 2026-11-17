"""Add durable request-budget leases for controlled gateway generations.

Revision ID: 0007
Revises: 0006
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None


def upgrade() -> None:
    """Create the bounded gateway credit-block ledger."""
    op.create_table(
        "runtime_budget_leases",
        sa.Column("lease_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("engagement_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("generation", sa.Text(), nullable=False),
        sa.Column("policy_fingerprint", sa.Text(), nullable=False),
        sa.Column("granted", sa.Integer(), nullable=False),
        sa.Column("settled_sent", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("settled_unused", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("state", sa.Text(), nullable=False, server_default="open"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("granted >= 0", name="ck_runtime_budget_leases_granted"),
        sa.CheckConstraint("settled_sent >= 0", name="ck_runtime_budget_leases_sent"),
        sa.CheckConstraint("settled_unused >= 0", name="ck_runtime_budget_leases_unused"),
        sa.CheckConstraint("settled_sent + settled_unused <= granted", name="ck_runtime_budget_leases_settled"),
        sa.CheckConstraint("state IN ('open', 'sealed', 'uncertain')", name="ck_runtime_budget_leases_state"),
        sa.ForeignKeyConstraint(["engagement_id"], ["engagements.id"]),
        sa.ForeignKeyConstraint(["session_id"], ["sessions.id"]),
        sa.PrimaryKeyConstraint("lease_id"),
    )
    op.create_index("ix_runtime_budget_leases_engagement_id", "runtime_budget_leases", ["engagement_id"])
    op.create_index("ix_runtime_budget_leases_session_id", "runtime_budget_leases", ["session_id"])


def downgrade() -> None:
    """Remove the runtime lease ledger."""
    op.drop_index("ix_runtime_budget_leases_session_id", table_name="runtime_budget_leases")
    op.drop_index("ix_runtime_budget_leases_engagement_id", table_name="runtime_budget_leases")
    op.drop_table("runtime_budget_leases")
