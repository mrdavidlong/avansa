"""Web chat takeover: a person joins the customer's chat, the AI steps back, then hands back.

Why: when a web chat customer asks for a person, a callback later is a
poor substitute if someone on the team is free right now. PRD §10 makes
"human takeover with one click" and "owner quick-reply" P0s
(docs/plans/escalation.md, Phase 2b).

How it works:
  - `join` marks the conversation taken over by a name. While it is,
    POST /chat/message saves the customer's message and the AI stays silent.
  - The person's replies are saved as Message(sender_type="owner",
    sender_name=...). The widget finds them by checking every few seconds
    (`poll`), which also records that the customer is still on the page.
  - `hand_back` clears the takeover; the AI answers the customer's next
    message with the person's replies in its history.
  - If the AI told a chat customer "I've asked a team member to join" and
    nobody has joined after NOBODY_JOINED_AFTER, the next poll adds one AI
    message saying the team will call back instead. That check rides on the
    widget's own polls, so no scheduler job is needed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Conversation, Customer, Message

# How long a chat customer waits for someone to join before the AI says the
# team will call back instead.
NOBODY_JOINED_AFTER = timedelta(minutes=3)
# A widget that checked in this recently counts as "customer is on the page".
VISITOR_ONLINE_WINDOW = timedelta(seconds=30)
# conversations.state_json keys:
#   AWAITING_KEY: the AI told the customer someone would join this chat.
#   NOBODY_JOINED_KEY: the "the team will call you back" message was sent.
AWAITING_KEY = "awaiting_human_in_chat"
NOBODY_JOINED_KEY = "nobody_joined_message_sent"
# How far back each check's cursor reaches into the previous check, so a
# message committed while a check was running is never skipped.
POLL_OVERLAP = timedelta(seconds=10)
# The longest reply a person can send in one message.
MAX_REPLY_LENGTH = 2000


def _aware(moment: datetime | None) -> datetime | None:
    """A stored time as aware UTC (SQLite returns naive)."""
    if moment is None:
        return None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def visitor_online(conversation: Conversation, now: datetime | None = None) -> bool:
    """True when this chat's widget checked in within VISITOR_ONLINE_WINDOW."""
    seen = _aware(conversation.visitor_seen_at)
    now = now or datetime.now(UTC)
    return (
        conversation.channel == "chat" and seen is not None and now - seen <= VISITOR_ONLINE_WINDOW
    )


@dataclass(frozen=True)
class JoinResult:
    """What happened when someone tried to join the chat."""

    joined: bool  # True if they're in (now or already)
    taken_over_by: str | None  # who is in the chat


async def join(
    db: AsyncSession, conversation: Conversation, name: str, via: UUID | None = None
) -> JoinResult:
    """Put `name` in the chat and pause the AI. Refused if someone else is already in.

    Args:
        db: Active session; the caller commits.
        conversation: A web chat conversation.
        name: Who is joining, shown to the customer ("Tom").
        via: The claim link they joined through, or None from the Inbox.

    Returns:
        joined=True when they're now (or were already) the one in the chat.
    """
    if conversation.taken_over_by and conversation.taken_over_by != name:
        return JoinResult(False, conversation.taken_over_by)
    if conversation.taken_over_by is None:
        conversation.taken_over_by = name
        conversation.taken_over_at = datetime.now(UTC)
        conversation.taken_over_via = via
        await db.flush()
    return JoinResult(True, conversation.taken_over_by)


async def hand_back(db: AsyncSession, conversation: Conversation) -> None:
    """End the takeover; the AI answers the customer's next message. The caller commits."""
    conversation.taken_over_by = None
    conversation.taken_over_at = None
    conversation.taken_over_via = None
    await db.flush()


async def human_reply(
    db: AsyncSession, conversation: Conversation, name: str, body: str
) -> Message:
    """Save a person's reply in the chat; the widget picks it up on its next check.

    Raises:
        ValueError: the reply is empty or longer than MAX_REPLY_LENGTH.
    """
    text = body.strip()
    if not text:
        raise ValueError("The reply is empty.")
    if len(text) > MAX_REPLY_LENGTH:
        raise ValueError(f"Replies are limited to {MAX_REPLY_LENGTH} characters.")
    message = Message(
        conversation_id=conversation.id,
        direction="out",
        sender_type="owner",
        sender_name=name,
        body=text,
    )
    db.add(message)
    await db.flush()
    await db.refresh(message)
    return message


async def _callback_phone(db: AsyncSession, conversation: Conversation) -> str | None:
    if conversation.customer_id is None:
        return None
    customer = await db.get(Customer, conversation.customer_id)
    return customer.phone if customer else None


def _spoken_phone(phone: str) -> str:
    """'+12065550100' -> '(206) 555-0100' for the chat message; other formats unchanged."""
    if len(phone) == 12 and phone.startswith("+1"):
        return f"({phone[2:5]}) {phone[5:8]}-{phone[8:]}"
    return phone


async def note_visit_and_check_wait(db: AsyncSession, conversation: Conversation) -> None:
    """Record that the widget checked in; if nobody joined in time, tell the customer once.

    The "nobody joined" message goes out only when the AI promised someone
    would join (AWAITING_KEY), the escalation is still open and unclaimed,
    nobody is in the chat, and NOBODY_JOINED_AFTER has passed since it opened.
    The caller commits.
    """
    now = datetime.now(UTC)
    conversation.visitor_seen_at = now
    state = dict(conversation.state_json or {})
    opened = _aware(conversation.escalated_at)
    if (
        state.get(AWAITING_KEY)
        and not state.get(NOBODY_JOINED_KEY)
        and conversation.taken_over_by is None
        and conversation.escalation_claimed_by is None
        and conversation.escalation_status == "needs_review"
        and opened is not None
        and now - opened >= NOBODY_JOINED_AFTER
    ):
        phone = await _callback_phone(db, conversation)
        reach = f" at {_spoken_phone(phone)}" if phone else ""
        db.add(
            Message(
                conversation_id=conversation.id,
                direction="out",
                sender_type="ai",
                body=(
                    "Sorry, nobody on the team could join the chat just now. Someone will call "
                    f"you{reach} as soon as they can."
                ),
            )
        )
        state[NOBODY_JOINED_KEY] = True
        conversation.state_json = state
    await db.flush()


async def messages_after(
    db: AsyncSession,
    conversation: Conversation,
    after: datetime | None,
    include_customer: bool,
) -> list[Message]:
    """Messages saved at or after `after` (all of them when None), oldest first.

    Inclusive on purpose: rows saved in one transaction share a timestamp,
    so a strict ">" could skip a message saved alongside the last one seen.
    Callers drop ids they already have. The widget leaves out the
    customer's own messages (it already shows them); the person in the chat
    sees everything.
    """
    query = select(Message).where(Message.conversation_id == conversation.id)
    if after is not None:
        query = query.where(Message.created_at >= after)
    if not include_customer:
        query = query.where(Message.sender_type != "customer")
    return list((await db.scalars(query.order_by(Message.created_at))).all())
