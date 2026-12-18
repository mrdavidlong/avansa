"""add service price note

What a service's price covers when it isn't the whole cost ("diagnostic visit
only"). Every existing service gets NULL (no note), so nothing the AI says
changes until an owner writes one.

Revision ID: 0a09d8654996
Revises: 7618c432ab10
Create Date: 2026-12-17 20:42:55.745657

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0a09d8654996'
down_revision: Union[str, None] = '7618c432ab10'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'service_catalog_items', sa.Column('price_note', sa.String(length=200), nullable=True)
    )


def downgrade() -> None:
    op.drop_column('service_catalog_items', 'price_note')
