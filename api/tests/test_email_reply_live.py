"""Live check of the AI's email answers (real LLM call; marked live_llm, not run by default).

Run before changing EMAIL_CHANNEL_NOTE in app/services/email_inbound.py:

    cd api && uv run pytest -m live_llm tests/test_email_reply_live.py
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.graph import run_chat_turn
from app.models import Business, Conversation
from app.services.email_inbound import EMAIL_CHANNEL_NOTE, format_email_answer

pytestmark = [pytest.mark.asyncio, pytest.mark.live_llm]


async def test_email_answer_reads_like_an_email(db: AsyncSession) -> None:
    """A customer emails a question: the formatted email is plain text (no markdown),
    greets them by first name, signs off with the business name, has one greeting
    only, and doesn't offer to text them."""
    business = Business(
        id=uuid.uuid4(),
        name="Mike's HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
        settings_json={"booking_mode": "none"},
    )
    db.add(business)
    conv = Conversation(business_id=business.id, channel="email", status="open", state_json={})
    db.add(conv)
    await db.flush()

    answer = await run_chat_turn(
        business_id=str(business.id),
        conversation_id=str(conv.id),
        user_message="Hi, this is Ana Lopez. Do you do furnace tune-ups, and roughly what do they cost?",
        prior_messages=[],
        db=db,
        source="email",
        channel_note=EMAIL_CHANNEL_NOTE,
    )
    email = format_email_answer(answer, "Ana", business.name)
    assert "**" not in email and "##" not in email, email
    assert email.startswith("Hi Ana,\n\n"), email
    assert email.endswith("\n\nMike's HVAC"), email
    assert email.lower().count("hi ana") == 1, email
    assert "text you" not in email.lower(), email
