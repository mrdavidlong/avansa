"""add service required skills

Every existing service gets [] (no required skills), so who can be booked for
what is unchanged until an owner picks skills in Settings.

Revision ID: 43ec7f3bc044
Revises: 07156adef03f
Create Date: 2026-11-16 00:35:58.902989

"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "43ec7f3bc044"
down_revision: Union[str, None] = "07156adef03f"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "service_catalog_items",
        sa.Column(
            "required_skills_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="[]",
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("service_catalog_items", "required_skills_json")
