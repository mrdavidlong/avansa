"""rename settings_json key travel_buffer_min -> appointment_gap_min

The per-business buffer padded around each booking was surfaced to owners as
"Travel time between appointments", which over-fit the field-service framing.
It's now "Gap between appointments" in the UI, with the stored key and all
internal names renamed to appointment_gap_min. This migrates any rows that
already hold the old key. Idempotent — fresh DBs whose seed writes
appointment_gap_min match nothing here.

Revision ID: e3f4a5b6c7d8
Revises: d2e3f4a5b6c7
Create Date: 2026-06-17 00:00:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

# revision identifiers, used by Alembic.
revision: str = 'e3f4a5b6c7d8'
down_revision: Union[str, None] = 'd2e3f4a5b6c7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _rename_key(old: str, new: str) -> None:
    # Copy the old key's value to the new key, then drop the old key. Scoped to
    # rows that actually have the old key so untouched businesses stay as-is.
    op.get_bind().execute(
        text(
            "UPDATE businesses "
            "SET settings_json = "
            f"  (settings_json - '{old}') || jsonb_build_object('{new}', settings_json->'{old}') "
            f"WHERE settings_json ? '{old}'"
        )
    )


def upgrade() -> None:
    _rename_key("travel_buffer_min", "appointment_gap_min")


def downgrade() -> None:
    _rename_key("appointment_gap_min", "travel_buffer_min")
