"""add bookings.meeting_url

Stores the video-call link (Google Meet) minted when a business has video
meetings enabled and the booking syncs to Google Calendar. Nullable — in-person
bookings and businesses that haven't opted in leave it null.

Revision ID: f4a5b6c7d8e9
Revises: e3f4a5b6c7d8
Create Date: 2026-06-28 00:00:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'f4a5b6c7d8e9'
down_revision: Union[str, None] = 'e3f4a5b6c7d8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("bookings", sa.Column("meeting_url", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("bookings", "meeting_url")
