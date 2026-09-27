"""add conversation escalation fields

Gives "a human needs to get back to this customer" a real, queryable home on
`conversations`. Until now the only trace of an escalation was a `tool_logs`
row written by the `handoff_to_human` tool, and `tool_logs` has no
`conversation_id` — so the row could not be joined back to the conversation it
came from, and nothing in the dashboard could surface it. The agent promised
the customer a follow-up and the product had no way to deliver on it (PRD §11).

Deliberately NOT modelled as a `conversations.status` value. `status` tracks the
phone-session lifecycle and is overwritten with "closed" at end of call, which
would erase an escalation seconds after the most common case: a handoff at the
end of a phone call. Separate columns also keep "call closed AND needs human"
representable.

No backfill. Historical escalations exist only as `tool_logs` rows with no
conversation reference, so there is nothing to backfill them from; every
existing conversation correctly starts at NULL ("nothing needed").

Revision ID: 49b9087bedef
Revises: fef869ed3c0f
Create Date: 2026-09-26 22:53:48.716622

"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "49b9087bedef"
down_revision: Union[str, None] = "fef869ed3c0f"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "conversations", sa.Column("escalation_status", sa.String(length=16), nullable=True)
    )
    op.add_column(
        "conversations", sa.Column("escalation_trigger", sa.String(length=32), nullable=True)
    )
    op.add_column("conversations", sa.Column("escalation_reason", sa.Text(), nullable=True))
    op.add_column(
        "conversations",
        sa.Column("escalation_handled_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        op.f("ix_conversations_escalation_status"),
        "conversations",
        ["escalation_status"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_conversations_escalation_status"), table_name="conversations")
    op.drop_column("conversations", "escalation_handled_at")
    op.drop_column("conversations", "escalation_reason")
    op.drop_column("conversations", "escalation_trigger")
    op.drop_column("conversations", "escalation_status")
