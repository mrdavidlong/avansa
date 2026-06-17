"""rename booking_mode value sms_link -> booking_link

The booking_mode value "sms_link" was a misnomer: the mode also surfaces the
owner's scheduling URL inline in web chat (no SMS involved), so it was renamed
to "booking_link" in code. This migrates any rows that already hold the old
value. Idempotent — fresh DBs whose backfill already emits "booking_link" match
nothing here.

Revision ID: d2e3f4a5b6c7
Revises: c1d2e3f4a5b6
Create Date: 2026-06-16 00:00:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

# revision identifiers, used by Alembic.
revision: str = 'd2e3f4a5b6c7'
down_revision: Union[str, None] = 'c1d2e3f4a5b6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.get_bind().execute(
        text(
            "UPDATE businesses "
            "SET settings_json = jsonb_set(settings_json, '{booking_mode}', '\"booking_link\"') "
            "WHERE settings_json->>'booking_mode' = 'sms_link'"
        )
    )


def downgrade() -> None:
    op.get_bind().execute(
        text(
            "UPDATE businesses "
            "SET settings_json = jsonb_set(settings_json, '{booking_mode}', '\"sms_link\"') "
            "WHERE settings_json->>'booking_mode' = 'booking_link'"
        )
    )
