"""add sms_opt_outs table

Moves SMS opt-outs off `customers.preferences_json.sms_opt_out` and onto their
own table, keyed on the (recipient, sending number) pair that US carriers
actually enforce on.

Why the move: the flag lived on a business-scoped Customer row, but customer
dedupe matches phone strings exactly, so the same person reaching us with a
differently formatted number got a fresh row with no flag — and we'd try to text
someone who had said STOP. Keying on the phone number itself closes that hole.

Backfill uses the wildcard sending number '*' because the existing flags were
recorded when every business shared one Avansa number: we can't know which
number each customer texted, and the safe reading of an ambiguous opt-out is the
broadest one. The stale JSON key is removed here and restored by downgrade().

Revision ID: fef869ed3c0f
Revises: f4a5b6c7d8e9
Create Date: 2026-08-31 18:14:01.592581

"""

from __future__ import annotations

import re
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'fef869ed3c0f'
down_revision: Union[str, None] = 'f4a5b6c7d8e9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Deliberately duplicated from app.services.sms / app.models rather than
# imported: a migration must keep behaving the same as the day it was written,
# and importing app code would let a later refactor silently change what this
# historical backfill did.
_E164_RE = re.compile(r"^\+[1-9]\d{7,14}$")
_ALL_SENDING_NUMBERS = "*"


def _normalize_e164(raw: str) -> str | None:
    """Copy of app.services.sms.normalize_e164, frozen at this revision."""
    if not raw:
        return None
    digits = re.sub(r"[^\d+]", "", raw)
    if digits.startswith("+"):
        candidate = digits
    elif len(digits) == 10:
        candidate = f"+1{digits}"
    elif len(digits) == 11 and digits.startswith("1"):
        candidate = f"+{digits}"
    else:
        candidate = f"+{digits}"
    return candidate if _E164_RE.match(candidate) else None


def upgrade() -> None:
    op.create_table(
        "sms_opt_outs",
        sa.Column("phone", sa.String(length=32), nullable=False),
        sa.Column("from_number", sa.String(length=32), nullable=False),
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("phone", "from_number"),
    )
    op.create_index(
        op.f("ix_sms_opt_outs_from_number"), "sms_opt_outs", ["from_number"], unique=False
    )
    op.create_index(op.f("ix_sms_opt_outs_phone"), "sms_opt_outs", ["phone"], unique=False)

    conn = op.get_bind()
    rows = conn.execute(
        sa.text(
            "SELECT phone FROM customers "
            "WHERE preferences_json ->> 'sms_opt_out' = 'true' AND phone IS NOT NULL"
        )
    ).fetchall()

    # Several customer rows can normalize to the same number (that duplication is
    # the bug this migration exists to fix), so dedupe before inserting into a
    # table with a unique constraint on the pair.
    numbers = {normalized for (phone,) in rows if (normalized := _normalize_e164(phone))}
    for number in sorted(numbers):
        conn.execute(
            sa.text(
                "INSERT INTO sms_opt_outs (phone, from_number) VALUES (:phone, :from_number)"
            ),
            {"phone": number, "from_number": _ALL_SENDING_NUMBERS},
        )

    # Drop the superseded key so nothing can read a stale opt-out. Compared via
    # ->> rather than the `?` containment operator, which collides with DBAPI
    # parameter binding.
    conn.execute(
        sa.text(
            "UPDATE customers SET preferences_json = preferences_json - 'sms_opt_out' "
            "WHERE preferences_json ->> 'sms_opt_out' IS NOT NULL"
        )
    )


def downgrade() -> None:
    # Restore the flag on every customer whose number has a standing opt-out, so
    # the rollback doesn't lose consent state.
    conn = op.get_bind()
    opted_out = {phone for (phone,) in conn.execute(sa.text("SELECT phone FROM sms_opt_outs"))}
    if opted_out:
        customers = conn.execute(
            sa.text("SELECT id, phone FROM customers WHERE phone IS NOT NULL")
        ).fetchall()
        for customer_id, phone in customers:
            if _normalize_e164(phone) in opted_out:
                conn.execute(
                    sa.text(
                        "UPDATE customers SET preferences_json = "
                        "preferences_json || '{\"sms_opt_out\": true}'::jsonb WHERE id = :id"
                    ),
                    {"id": customer_id},
                )

    op.drop_index(op.f("ix_sms_opt_outs_phone"), table_name="sms_opt_outs")
    op.drop_index(op.f("ix_sms_opt_outs_from_number"), table_name="sms_opt_outs")
    op.drop_table("sms_opt_outs")
