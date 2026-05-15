"""add system_prompt to conversations

Revision ID: 20260514_0004_conv_prompt
Revises: 20260514_0003_unique_agent_type
Create Date: 2026-05-14

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "20260514_0004_conv_prompt"
down_revision: Union[str, None] = "20260514_0003_unique_agent_type"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE conversations
        ADD COLUMN IF NOT EXISTS system_prompt TEXT
        """
    )
    op.execute(
        """
        ALTER TABLE conversations
        ADD COLUMN IF NOT EXISTS state_json JSONB NOT NULL DEFAULT '{}'::jsonb
        """
    )
    op.execute(
        """
        WITH prompt_messages AS (
            SELECT DISTINCT ON (conversation_id)
                id,
                conversation_id,
                body
            FROM messages
            WHERE direction = 'out'
              AND sender_type = 'ai'
              AND body LIKE '%Use the business timezone when interpreting dates%'
              AND body LIKE '%You are the AI receptionist%'
            ORDER BY conversation_id, created_at
        )
        UPDATE conversations c
        SET system_prompt = prompt_messages.body
        FROM prompt_messages
        WHERE c.id = prompt_messages.conversation_id
          AND c.system_prompt IS NULL
        """
    )
    op.execute(
        """
        DELETE FROM messages
        WHERE id IN (
            SELECT id
            FROM messages
            WHERE direction = 'out'
              AND sender_type = 'ai'
              AND body LIKE '%Use the business timezone when interpreting dates%'
              AND body LIKE '%You are the AI receptionist%'
        )
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE conversations
        DROP COLUMN IF EXISTS state_json
        """
    )
    op.execute(
        """
        ALTER TABLE conversations
        DROP COLUMN IF EXISTS system_prompt
        """
    )
