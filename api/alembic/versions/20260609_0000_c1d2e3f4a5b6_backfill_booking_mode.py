"""backfill businesses.settings_json.booking_mode

Collapses the two legacy booking flags (booking_enabled, sms_booking_link_enabled)
into a single explicit settings_json.booking_mode so the runtime reader
(app.models.business_booking_mode) needs no derivation logic. Each existing row
is migrated to the mode that matches its current behavior, then the redundant
flags are removed. booking_link_url is preserved (still used by booking_link mode).

Revision ID: c1d2e3f4a5b6
Revises: 4a1c8e9f2b03
Create Date: 2026-06-09 00:00:00.000000

"""
from __future__ import annotations

import json
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision: str = 'c1d2e3f4a5b6'
down_revision: Union[str, None] = '4a1c8e9f2b03'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _as_dict(raw: object) -> dict:
    """settings_json may come back as a dict (JSONB-aware driver) or a str."""
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw:
        return json.loads(raw)
    return {}


def _derive_mode(sj: dict) -> str:
    # Mirror the pre-migration behavior exactly. Legacy default for a missing
    # booking_enabled key was True (book by default), so treat missing as True.
    if sj.get("booking_enabled", True):
        return "calendar"
    if sj.get("sms_booking_link_enabled") and (sj.get("booking_link_url") or "").strip():
        return "booking_link"
    return "preferred_time"


def upgrade() -> None:
    bind = op.get_bind()
    rows = bind.execute(text("SELECT id, settings_json FROM businesses")).fetchall()
    for row in rows:
        sj = _as_dict(row.settings_json)
        sj["booking_mode"] = _derive_mode(sj)
        sj.pop("booking_enabled", None)
        sj.pop("sms_booking_link_enabled", None)
        bind.execute(
            text("UPDATE businesses SET settings_json = CAST(:sj AS JSONB) WHERE id = :id"),
            {"sj": json.dumps(sj), "id": row.id},
        )


def downgrade() -> None:
    bind = op.get_bind()
    rows = bind.execute(text("SELECT id, settings_json FROM businesses")).fetchall()
    for row in rows:
        sj = _as_dict(row.settings_json)
        mode = sj.pop("booking_mode", "none")
        # Reconstruct the legacy booleans from the mode.
        sj["booking_enabled"] = mode == "calendar"
        if mode == "booking_link":
            sj["sms_booking_link_enabled"] = True
        bind.execute(
            text("UPDATE businesses SET settings_json = CAST(:sj AS JSONB) WHERE id = :id"),
            {"sj": json.dumps(sj), "id": row.id},
        )
