"""simplify_lead_stages_and_booking_status

Revision ID: 44e41ddedf5b
Revises: 20260514_0005_conv_state
Create Date: 2026-05-15 21:43:50.991977

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '44e41ddedf5b'
down_revision: Union[str, None] = '20260514_0005_conv_state'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column('conversations', 'state_json',
               existing_type=postgresql.JSONB(astext_type=sa.Text()),
               server_default=None,
               existing_nullable=False)
    # Migrate removed lead stages: closed_won/closed_lost → booked
    op.execute("UPDATE leads SET stage = 'booked' WHERE stage IN ('closed_won', 'closed_lost')")
    # Migrate removed booking status: rescheduled → scheduled
    op.execute("UPDATE bookings SET status = 'scheduled' WHERE status = 'rescheduled'")


def downgrade() -> None:
    op.alter_column('conversations', 'state_json',
               existing_type=postgresql.JSONB(astext_type=sa.Text()),
               server_default=sa.text("'{}'::jsonb"),
               existing_nullable=False)
