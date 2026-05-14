"""bookings: prevent same-provider overlap with EXCLUDE constraint

Adds a GiST EXCLUDE constraint on bookings so the same provider cannot have
two overlapping bookings at the database level. This is the second line of
defense behind the NativeCalendarAdapter's pre-check.

The constraint:
  - keys on `provider_id` (equality) + `tstzrange(start_time, end_time)`
    (overlap)
  - excludes cancelled rows via WHERE clause
  - excludes rows with NULL provider_id (no provider → nothing to conflict
    with)

Needs the `btree_gist` extension for the `=` operator on a UUID column
inside a GiST EXCLUDE.

Revision ID: 20260512_0002_provider_excl
Revises: e6b6384ab8c1
Create Date: 2026-05-12

The revision slug is shortened to fit alembic_version.version_num VARCHAR(32);
keep new revision IDs ≤32 chars unless the column is widened first.
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "20260512_0002_provider_excl"
down_revision: Union[str, None] = "e6b6384ab8c1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
    op.execute(
        """
        DO $$ BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint WHERE conname = 'bookings_no_provider_overlap'
            ) THEN
                ALTER TABLE bookings
                ADD CONSTRAINT bookings_no_provider_overlap
                EXCLUDE USING gist (
                    provider_id WITH =,
                    tstzrange(start_time, end_time) WITH &&
                )
                WHERE (status <> 'cancelled' AND provider_id IS NOT NULL);
            END IF;
        END $$;
        """
    )


def downgrade() -> None:
    op.execute("ALTER TABLE bookings DROP CONSTRAINT IF EXISTS bookings_no_provider_overlap")
    # Leave the btree_gist extension in place — other tables may rely on it.
