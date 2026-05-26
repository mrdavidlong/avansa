"""add bookings.sync_error_reason

Revision ID: 4a1c8e9f2b03
Revises: 7422f3a5c040
Create Date: 2026-05-25 01:00:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '4a1c8e9f2b03'
down_revision: Union[str, None] = '7422f3a5c040'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('bookings', sa.Column('sync_error_reason', sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column('bookings', 'sync_error_reason')
