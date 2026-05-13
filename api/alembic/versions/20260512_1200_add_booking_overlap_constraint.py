"""add booking overlap exclusion constraint

This migration codifies the bookings_no_provider_overlap GIST exclusion
constraint that was previously applied directly to the DB but whose migration
file (20260512_0003_platform_admin) was accidentally deleted. We recreate it
here so the constraint is tracked in source control.

Revision ID: 20260512_1200_booking_overlap
Revises: e6b6384ab8c1
Create Date: 2026-05-12 12:00:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '20260512_1200_booking_overlap'
down_revision: Union[str, None] = 'e6b6384ab8c1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Ensure btree_gist extension exists (required for the GIST exclusion).
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")

    # Add the no-overlap constraint only if it doesn't already exist.
    # This handles the case where the DB already has it from the deleted migration.
    op.execute("""
        DO $$ BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint WHERE conname = 'bookings_no_provider_overlap'
            ) THEN
                ALTER TABLE bookings
                ADD CONSTRAINT bookings_no_provider_overlap
                EXCLUDE USING GIST (
                    provider_id WITH =,
                    tstzrange(start_time, end_time) WITH &&
                )
                WHERE (status <> 'cancelled' AND provider_id IS NOT NULL);
            END IF;
        END $$;
    """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE bookings
        DROP CONSTRAINT IF EXISTS bookings_no_provider_overlap
    """)
