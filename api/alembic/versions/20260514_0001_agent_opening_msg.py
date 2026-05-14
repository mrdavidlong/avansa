"""add opening_message to agents

Revision ID: 20260514_0001_agent_opening_msg
Revises: 20260512_0003_platform_admin, 20260512_1200_booking_overlap
Create Date: 2026-05-14

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20260514_0001_agent_opening_msg"
down_revision: Union[str, tuple[str, str], None] = (
    "20260512_0003_platform_admin",
    "20260512_1200_booking_overlap",
)
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("agents", sa.Column("opening_message", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("agents", "opening_message")
