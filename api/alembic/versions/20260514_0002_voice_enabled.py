"""rename agent enabled flag to voice_agent_enabled

Revision ID: 20260514_0002_voice_enabled
Revises: 20260514_0001_agent_opening_msg
Create Date: 2026-05-14

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "20260514_0002_voice_enabled"
down_revision: Union[str, None] = "20260514_0001_agent_opening_msg"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        DO $$ BEGIN
            IF EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_name = 'agents' AND column_name = 'enabled'
            ) AND NOT EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_name = 'agents' AND column_name = 'voice_agent_enabled'
            ) THEN
                ALTER TABLE agents RENAME COLUMN enabled TO voice_agent_enabled;
            ELSIF NOT EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_name = 'agents' AND column_name = 'voice_agent_enabled'
            ) THEN
                ALTER TABLE agents
                ADD COLUMN voice_agent_enabled BOOLEAN DEFAULT true NOT NULL;
            END IF;
        END $$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$ BEGIN
            IF EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_name = 'agents' AND column_name = 'voice_agent_enabled'
            ) AND NOT EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_name = 'agents' AND column_name = 'enabled'
            ) THEN
                ALTER TABLE agents RENAME COLUMN voice_agent_enabled TO enabled;
            END IF;
        END $$;
        """
    )
