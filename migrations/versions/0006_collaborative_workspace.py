"""Persist experience, investigation state, and discovery policy version.

Revision ID: 0006
Revises: 0005
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None


def upgrade() -> None:
    """Add the durable workspace state to sessions."""
    op.add_column("sessions", sa.Column("experience", sa.Text(), nullable=False, server_default="professional"))
    op.add_column("sessions", sa.Column("investigation_state", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")))
    op.add_column("sessions", sa.Column("policy_version", sa.Text(), nullable=True))


def downgrade() -> None:
    """Remove collaborative workspace columns."""
    op.drop_column("sessions", "policy_version")
    op.drop_column("sessions", "investigation_state")
    op.drop_column("sessions", "experience")
