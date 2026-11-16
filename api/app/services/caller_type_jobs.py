"""Classify a web chat's caller type once the chat has gone quiet.

A phone call has a clear end (Vapi's end-of-call report classifies it there);
a web chat doesn't. So each customer message makes sure one task is pending
for the chat, and the task runs `QUIET_PERIOD` after the last message. If
the visitor wrote again since it was booked, it moves itself to 30 minutes
after that message instead of classifying a half-finished chat. One pending
task per chat, however many messages it gets.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.caller_type import ensure_conversation_caller_type
from app.core.database import AsyncSessionLocal
from app.models import Conversation, Message, ScheduledTask
from app.services import scheduler
from app.services.scheduler import DueTask, Outcome

log = structlog.get_logger()

# The scheduler job name.
CALLER_TYPE_KIND = "classify_chat_caller_type"
# How long a chat must be quiet before it's classified.
QUIET_PERIOD = timedelta(minutes=30)


def _as_utc(moment: datetime) -> datetime:
    """SQLite hands back naive datetimes; treat them as the UTC they were stored as."""
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


async def schedule_chat_caller_type(
    session: AsyncSession, conversation: Conversation, now: datetime | None = None
) -> None:
    """Make sure a classification task is pending for this chat. Call after saving a customer message.

    Args:
        session: The request's session; the caller commits, so the task is
            saved with the message.
        conversation: The web chat.
        now: The current time (tests pass a fixed one).
    """
    now = now or datetime.now(UTC)
    pending = (
        await session.execute(
            select(ScheduledTask.id).where(
                ScheduledTask.kind == CALLER_TYPE_KIND,
                ScheduledTask.status == "pending",
                ScheduledTask.business_id == conversation.business_id,
                ScheduledTask.payload["conversation_id"].as_string() == str(conversation.id),
            )
        )
    ).first()
    if pending is not None:
        return
    await scheduler.schedule(
        session,
        CALLER_TYPE_KIND,
        now + QUIET_PERIOD,
        {"conversation_id": str(conversation.id)},
        business_id=conversation.business_id,
    )


async def classify_quiet_chat(task: DueTask) -> Outcome:
    """Scheduler handler: classify the chat, or move the task if the chat isn't quiet yet."""
    conversation_id = UUID(task.payload["conversation_id"])
    async with AsyncSessionLocal() as session:
        conversation = await session.get(Conversation, conversation_id)
        if conversation is None:
            return Outcome("skipped", "conversation deleted")
        last_message_at = (
            await session.execute(
                select(func.max(Message.created_at)).where(
                    Message.conversation_id == conversation_id
                )
            )
        ).scalar_one_or_none()
        if last_message_at is not None:
            quiet_from = _as_utc(last_message_at) + QUIET_PERIOD
            if quiet_from > datetime.now(UTC):
                await scheduler.schedule(
                    session,
                    CALLER_TYPE_KIND,
                    quiet_from,
                    task.payload,
                    business_id=task.business_id,
                )
                await session.commit()
                return Outcome("skipped", "chat still active; moved to after the latest message")
        caller_type = await ensure_conversation_caller_type(session, conversation)
        await session.commit()
    return Outcome("done", f"caller type {caller_type or 'not set'}")


def register_jobs() -> None:
    """Register the handler with the scheduler. Safe to call more than once.

    Not `rerun_if_cut_off`: a lost classification only leaves the chat
    unclassified (shown as a real contact), and the next message books a new task.
    """
    scheduler.register(CALLER_TYPE_KIND, classify_quiet_chat)
