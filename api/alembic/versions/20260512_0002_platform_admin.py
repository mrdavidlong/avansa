"""add platform_admin to users

Adds a boolean ``platform_admin`` column on ``users``. When true, the user is
an Avansa staff member and may impersonate any tenant via the
``X-Avansa-Acting-Business-Id`` request header. Defaults to false so existing
rows are unaffected.

Revision ID: 20260512_0002_platform_admin
Revises: 20260511_0001_initial
Create Date: 2026-05-12
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "20260512_0002_platform_admin"
down_revision: Union[str, None] = "20260511_0001_initial"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "platform_admin",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )


def downgrade() -> None:
    op.drop_column("users", "platform_admin")
