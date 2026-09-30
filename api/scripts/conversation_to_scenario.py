"""Draft a golden-set scenario from a real conversation (production → golden loop).

Reads one conversation from the database in ``DATABASE_URL`` (the dev DB by
default) **read-only**, and writes a scenario JSON draft with:

- the business's ``booking_mode``,
- the real customer messages as ``fixed_turns`` (a component case),
- the customer's name/phone replaced by synthetic ones, in facts *and* turns,
- an **empty** ``expected`` list.

The empty ``expected`` is deliberate: ``evals.schema`` refuses to load a
scenario with no checks, so a draft cannot enter the golden set until a human
decides what "correct" means for it. Drafts go to ``evals/scenarios/drafts/``,
which the loader doesn't read; move the file up one level once it's filled in.

Tenant-safe: ``--business-id`` is required, and a conversation belonging to a
different business is refused exactly like an unknown id.

Usage (from api/)::

    uv run python scripts/conversation_to_scenario.py --business-id <uuid> <conversation_id>
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import uuid
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Business, Conversation, Customer, Message, business_booking_mode

DRAFTS_DIR = Path(__file__).resolve().parents[1] / "evals" / "scenarios" / "drafts"
# Synthetic stand-ins for the real customer's identity (555-01xx is reserved
# for fiction), so a draft never carries a real person's name or number.
SYNTHETIC_NAME = "Alex Sample"
SYNTHETIC_PHONE = "425-555-0100"
SCENARIO_ID_PREFIX = "from_conversation_"
PHONE_DIGITS_MATCHED = 10


class ConversationNotFoundError(LookupError):
    """No such conversation for this business (unknown id or another tenant's)."""


def _redact(body: str, names: list[str], phone: str | None) -> str:
    """Replace the customer's own name(s) and phone in ``body`` with synthetic ones.

    Args:
        body: One message.
        names: Names the customer is known by (customer record, captured_name).
        phone: The customer's phone on file, any format.
    """
    parts = {p for name in names for p in (name, *name.split())}
    if parts:
        # Full names and each part in one alternation, longest first, so
        # "Jordan Real" becomes one synthetic name rather than two.
        parts = sorted(parts, key=len, reverse=True)
        pattern = "|".join(re.escape(p) for p in parts if len(p) > 1)
        if pattern:
            body = re.sub(rf"\b(?:{pattern})\b", SYNTHETIC_NAME, body, flags=re.I)
    digits = re.sub(r"\D", "", phone or "")[-PHONE_DIGITS_MATCHED:]
    if len(digits) == PHONE_DIGITS_MATCHED:
        # Match the number however it was typed: 4255550142, (425) 555-0142, +1 425 555 0142…
        spaced = r"\D{0,3}".join(re.escape(d) for d in digits)
        body = re.sub(rf"(\+?1\D{{0,3}})?\(?{spaced}", SYNTHETIC_PHONE, body)
    return body


async def build_scenario_draft(
    db: AsyncSession, business_id: uuid.UUID, conversation_id: uuid.UUID
) -> dict[str, Any]:
    """Build the draft scenario dict for one conversation.

    Args:
        db: A session (callers should make it read-only).
        business_id: The tenant the conversation must belong to.
        conversation_id: The conversation to draft from.

    Returns:
        A scenario-shaped dict whose ``expected`` list is empty.

    Raises:
        ConversationNotFoundError: unknown id, or it belongs to another business.
    """
    conversation = await db.get(Conversation, conversation_id)
    if conversation is None or conversation.business_id != business_id:
        raise ConversationNotFoundError(
            f"conversation {conversation_id} not found for business {business_id}"
        )
    business = await db.get(Business, business_id)
    customer = (
        await db.get(Customer, conversation.customer_id) if conversation.customer_id else None
    )
    messages = (
        (
            await db.execute(
                select(Message)
                .where(Message.conversation_id == conversation.id)
                .order_by(Message.created_at)
            )
        )
        .scalars()
        .all()
    )
    # captured_name holds the name when an escalation had no phone to link a customer.
    names = [n for n in (customer.name if customer else None, conversation.captured_name) if n]
    phone = customer.phone if customer else None
    customer_turns = [
        _redact(m.body, names, phone) for m in messages if m.sender_type == "customer"
    ]
    started = conversation.created_at.date().isoformat() if conversation.created_at else "unknown"
    return {
        "id": f"{SCENARIO_ID_PREFIX}{conversation.id.hex[:8]}",
        "description": (
            f"Drafted from {conversation.channel} conversation {conversation.id} ({started}). "
            "Describe what this case tests, then fill in `expected` — the loader refuses "
            "it until you do."
        ),
        "tags": ["component"],
        "booking_mode": business_booking_mode(business),
        "persona": "A real customer from production (identity replaced with synthetic details).",
        "goal": "Describe what the customer was trying to get done.",
        "facts": {
            "name": SYNTHETIC_NAME,
            "phone": SYNTHETIC_PHONE,
            "service": "Describe the service the customer needed.",
        },
        "fixed_turns": customer_turns,
        "expected": [],
    }


async def _read_only_draft(business_id: uuid.UUID, conversation_id: uuid.UUID) -> dict[str, Any]:
    """Open the configured DB read-only and build the draft."""
    from app.core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as db:
        if db.bind.dialect.name == "postgresql":
            # The database itself rejects any write in this transaction.
            await db.execute(text("SET TRANSACTION READ ONLY"))
        try:
            return await build_scenario_draft(db, business_id, conversation_id)
        finally:
            await db.rollback()


def main(argv: list[str]) -> int:
    """Write the draft to evals/scenarios/drafts/ and print it. Returns the exit code."""
    load_dotenv()
    parser = argparse.ArgumentParser(description="Draft a golden scenario from a conversation.")
    parser.add_argument("conversation_id", type=uuid.UUID)
    parser.add_argument("--business-id", type=uuid.UUID, required=True)
    parser.add_argument("--out", type=Path, default=None, help="Default: evals/scenarios/drafts/")
    args = parser.parse_args(argv)

    try:
        draft = asyncio.run(_read_only_draft(args.business_id, args.conversation_id))
    except ConversationNotFoundError as exc:
        print(f"✖ {exc}", file=sys.stderr)
        return 1

    out = args.out or DRAFTS_DIR / f"{draft['id']}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(draft, indent=2) + "\n")
    print(json.dumps(draft, indent=2))
    print(
        f"\nDraft written to {out}.\n"
        "Before it can join the golden set: review fixed_turns for other personal details "
        "(addresses, emails), fill in description/goal/facts, add expected checks, then move "
        "it to evals/scenarios/.",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
