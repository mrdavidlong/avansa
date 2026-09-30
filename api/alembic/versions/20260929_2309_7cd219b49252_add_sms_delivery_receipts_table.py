"""add sms_delivery_receipts table

Backs backlog #32: Twilio's delivery-status callback carries only the message
SID, nothing that identifies our conversation, so this table is a lookup index
(sid -> conversation_id) written at send time for owner-alert SMS. Fresh empty
table — no backfill needed.

Revision ID: 7cd219b49252
Revises: a9d8359ed357
Create Date: 2026-09-29 23:09:23.201345

"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "7cd219b49252"
down_revision: Union[str, None] = "a9d8359ed357"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "sms_delivery_receipts",
        sa.Column("sid", sa.String(length=64), nullable=False),
        sa.Column("conversation_id", sa.UUID(), nullable=False),
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_sms_delivery_receipts_conversation_id"),
        "sms_delivery_receipts",
        ["conversation_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_sms_delivery_receipts_sid"), "sms_delivery_receipts", ["sid"], unique=True
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_sms_delivery_receipts_sid"), table_name="sms_delivery_receipts")
    op.drop_index(
        op.f("ix_sms_delivery_receipts_conversation_id"), table_name="sms_delivery_receipts"
    )
    op.drop_table("sms_delivery_receipts")
