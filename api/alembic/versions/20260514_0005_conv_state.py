"""add state_json to conversations

Revision ID: 20260514_0005_conv_state
Revises: 20260514_0004_conv_prompt
Create Date: 2026-05-14

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "20260514_0005_conv_state"
down_revision: Union[str, None] = "20260514_0004_conv_prompt"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE conversations
        ADD COLUMN IF NOT EXISTS state_json JSONB NOT NULL DEFAULT '{}'::jsonb
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE conversations
        DROP COLUMN IF EXISTS state_json
        """
    )
