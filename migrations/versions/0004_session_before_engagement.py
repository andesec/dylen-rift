"""Allow a session before it has an engagement.

Sessions are recorded at the operator's first input so an onboarding-only run is
still visible and resumable-listable; the engagement is attached after the
authorization gate.

Revision ID: 0004
Revises: 0003
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.alter_column("sessions", "engagement_id", existing_type=UUID, nullable=True)
    op.create_index("ix_sessions_engagement_id", "sessions", ["engagement_id"])


def downgrade() -> None:
    op.drop_index("ix_sessions_engagement_id", table_name="sessions")
    op.alter_column("sessions", "engagement_id", existing_type=UUID, nullable=False)
