"""retire qualified lead stage

Folds the legacy "qualified" lead stage into "new". Nothing has set it for a
while (the AI only writes new / booked), it meant the same thing to an owner
(asked for service, nothing scheduled), and the dashboard already showed it as
"Lead". Removing it from LEAD_STAGES needs the last rows moved first, or the
outcome API would reject a tap on them. Data only; no schema change.

Revision ID: 7618c432ab10
Revises: a535fb389b56
Create Date: 2026-11-30 23:15:48.500212

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = '7618c432ab10'
down_revision: Union[str, None] = 'a535fb389b56'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Move every "qualified" lead to "new"; stage_changed_at is left as it was."""
    op.execute("UPDATE leads SET stage = 'new' WHERE stage = 'qualified'")


def downgrade() -> None:
    """No-op: which "new" leads were once "qualified" isn't recorded, and both
    mean the same open request, so there's nothing safe to restore."""
