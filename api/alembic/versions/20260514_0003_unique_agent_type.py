"""ensure one agent row per business and type

Revision ID: 20260514_0003_unique_agent_type
Revises: 20260514_0002_voice_enabled
Create Date: 2026-05-14

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "20260514_0003_unique_agent_type"
down_revision: Union[str, None] = "20260514_0002_voice_enabled"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        DELETE FROM agents a
        USING agents newer
        WHERE a.business_id = newer.business_id
          AND a.type = newer.type
          AND (
            newer.updated_at > a.updated_at
            OR (newer.updated_at = a.updated_at AND newer.created_at > a.created_at)
            OR (
              newer.updated_at = a.updated_at
              AND newer.created_at = a.created_at
              AND newer.id::text > a.id::text
            )
          )
        """
    )
    op.create_unique_constraint(
        "uq_agents_business_type",
        "agents",
        ["business_id", "type"],
    )


def downgrade() -> None:
    op.drop_constraint("uq_agents_business_type", "agents", type_="unique")
