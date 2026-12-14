"""Limits on the public web chat, so a script or a runaway visitor can't run up the AI bill.

Anyone can open a business's chat without signing in, and every answer costs money. Past a
limit, the customer gets a fixed reply written here, with no AI call. The limits sit far
above a normal chat: a typical one is under 10 customer messages of a sentence or two.

For comparison (checked 2026-12-13): Zendesk allows 4,096 characters a message; Chatbase
answers at most 20 messages every 4 minutes per visitor by default; ChatLab suggests 40
every 2.5 minutes per chat.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Business, Conversation, Message
from app.services.booking_notifications import display_phone

log = structlog.get_logger()

# About a page of text. Longer is almost always a pasted document.
MAX_MESSAGE_CHARS = 2_000
# Customer messages the AI answers in one chat.
MAX_MESSAGES_PER_CHAT = 50
# Customer messages the AI answers for one business in any 24 hours, over all its chats:
# roughly 60 to 100 ordinary chats.
MAX_MESSAGES_PER_BUSINESS_PER_DAY = 500

# Ends every limit reply. The AI isn't reading these messages, so it can't spot an emergency.
_EMERGENCY_LINE = "If anyone is in danger, get to a safe place and call 911 first."


async def limit_reply(
    db: AsyncSession, business: Business, conversation: Conversation, message: str
) -> str | None:
    """The fixed reply when a chat message is over a limit, or None when the AI may answer.

    Call it after saving the customer's message, which is included in the counts.

    Args:
        db: The current session.
        business: The business being contacted.
        conversation: The chat the message belongs to.
        message: The customer's full message, before any shortening.
    """
    if len(message) > MAX_MESSAGE_CHARS:
        log.info("chat.limit_reached", limit="message_length", business_id=str(business.id))
        return (
            f"That message is too long for me to read. Could you send it again in under "
            f"{MAX_MESSAGE_CHARS:,} characters? {_EMERGENCY_LINE}"
        )

    in_this_chat = await db.scalar(
        select(func.count(Message.id)).where(
            Message.conversation_id == conversation.id, Message.sender_type == "customer"
        )
    )
    if (in_this_chat or 0) > MAX_MESSAGES_PER_CHAT:
        log.warning("chat.limit_reached", limit="chat", business_id=str(business.id))
        return _contact_reply(business, "We've reached the limit for this chat.")

    today = await db.scalar(
        select(func.count(Message.id))
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(
            Conversation.business_id == business.id,
            Conversation.channel == "chat",
            Message.sender_type == "customer",
            Message.created_at > datetime.now(UTC) - timedelta(days=1),
        )
    )
    if (today or 0) > MAX_MESSAGES_PER_BUSINESS_PER_DAY:
        log.warning("chat.limit_reached", limit="business_day", business_id=str(business.id))
        return _contact_reply(business, "Our chat is very busy right now.")
    return None


def _contact_reply(business: Business, reason: str) -> str:
    """``reason``, how to reach the business instead, and the emergency line."""
    how = (
        f"Please call us at {display_phone(business.business_phone)} and we'll help you."
        if business.business_phone
        else "Please contact us directly and we'll help you."
    )
    return f"{reason} {how} {_EMERGENCY_LINE}"
