"""Deterministic conversation summarization.

The receptionist agent is *instructed* to call ``update_lead_intake`` with a
``conversation_summary`` (see concierge.j2), but agents are unreliable and
sometimes skip it — especially on short calls, hand-offs, or when the customer
hangs up mid-flow. To guarantee that every booking has a usable summary on the
lead detail page, booking detail page, and Google Calendar event, we
deterministically generate one server-side when needed.

This module is intentionally thin: one function takes a Lead, finds its
messages, asks the configured LLM for a 2–4 sentence summary, and returns the
text. Callers (booking tool, lead GET endpoint) decide when to invoke it and
persist the result on ``lead.conversation_summary``.
"""

from __future__ import annotations

import structlog
from datetime import datetime, timezone
from uuid import UUID

from langchain_core.messages import HumanMessage, SystemMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.graph import _build_llm, _extract_text
from app.core.config import settings
from app.models import Conversation, Lead, Message

log = structlog.get_logger()


_SYSTEM_PROMPT = (
    "You write concise post-call summaries for service-business owners. "
    "Given a transcript between the AI receptionist and a customer, write a "
    "2–4 sentence plain-English summary capturing: the problem or service "
    "requested, key intake details (equipment, symptoms, urgency, address if "
    "mentioned), and what was agreed (booking, callback, hand-off). Do not "
    "include greetings, pleasantries, or speculation. Write in past tense, "
    "third person."
)


async def build_transcript(db: AsyncSession, conversation_id: UUID) -> str | None:
    """Render one conversation's messages as a plain-text transcript.

    Filters to substantive customer/AI/owner exchanges — tool-only or empty
    rows don't help an LLM reading the conversation. Returns ``None`` when
    nothing substantive remains, which callers should treat as "no transcript
    to work with" rather than an error.

    Shared by the summarizer and the sentiment scorer so both read an identical
    view of the exchange.
    """
    msg_stmt = (
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at.asc())
    )
    messages = list((await db.execute(msg_stmt)).scalars().all())
    transcript_lines: list[str] = []
    for m in messages:
        if not m.body or not m.body.strip():
            continue
        if m.sender_type == "customer":
            role = "Customer"
        elif m.sender_type == "ai":
            role = "Receptionist"
        elif m.sender_type == "owner":
            role = "Owner"
        else:
            continue
        transcript_lines.append(f"{role}: {m.body.strip()}")

    if not transcript_lines:
        return None
    return "\n".join(transcript_lines)


async def summarize_lead_conversation(
    db: AsyncSession, lead_id: UUID
) -> str | None:
    """Generate a conversation summary for a lead from its message history.

    Returns ``None`` if there are no usable customer/AI messages — the caller
    should treat that as "no summary available" and not overwrite the field.

    Does not persist. The caller is responsible for assigning the returned
    string to ``lead.conversation_summary`` and flushing in their own
    transaction.
    """
    conv_stmt = (
        select(Conversation)
        .where(Conversation.lead_id == lead_id)
        .order_by(Conversation.created_at.desc())
        .limit(1)
    )
    conv = (await db.execute(conv_stmt)).scalar_one_or_none()
    if conv is None:
        return None

    transcript = await build_transcript(db, conv.id)
    if transcript is None:
        return None

    try:
        # Nobody is waiting on this and it's a short recap, so the cheaper model does it.
        llm = _build_llm(model=settings.background_model)
        response = await llm.ainvoke(
            [
                SystemMessage(content=_SYSTEM_PROMPT),
                HumanMessage(content=f"Transcript:\n{transcript}\n\nSummary:"),
            ]
        )
    except Exception as exc:
        log.warning("summarize_lead_conversation.llm_error", lead_id=str(lead_id), error=str(exc))
        return None

    return _extract_text(response.content).strip() or None


def _as_utc(dt: datetime | None) -> datetime | None:
    """Coerce a datetime to UTC-aware, treating naive values as already UTC.

    SQLite (used in unit tests) drops tzinfo on read, so the same column round-
    trips as aware in Postgres and naive in SQLite. Comparing the two raises
    ``TypeError``; normalizing here keeps the logic identical across both.
    """
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


async def _latest_message_timestamp(db: AsyncSession, lead_id: UUID) -> datetime | None:
    """Return the created_at of the newest Message for this lead's conversation."""
    stmt = (
        select(Message.created_at)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(Conversation.lead_id == lead_id)
        .order_by(Message.created_at.desc())
        .limit(1)
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def ensure_lead_summary(
    db: AsyncSession, lead: Lead, force: bool = False
) -> None:
    """Populate ``lead.conversation_summary`` when it's missing or stale.

    Freshness rule:
      * ``force=True`` → always regenerate (use at end-of-call when the full
        transcript has just been persisted and is canonical).
      * No existing summary → generate.
      * Summary exists but a Message is newer than
        ``conversation_summary_updated_at`` → regenerate.
      * Otherwise → skip.

    Errors during generation are swallowed so they never block the calling
    request.
    """
    should_generate = force or not lead.conversation_summary
    if not should_generate:
        latest = await _latest_message_timestamp(db, lead.id)
        stamped = lead.conversation_summary_updated_at
        # Normalize to UTC-aware so naive datetimes (SQLite in tests strips
        # tzinfo on read) compare cleanly against timezone-aware ones.
        latest = _as_utc(latest)
        stamped = _as_utc(stamped)
        if latest and (stamped is None or latest > stamped):
            should_generate = True

    if not should_generate:
        return

    summary = await summarize_lead_conversation(db, lead.id)
    if summary:
        lead.conversation_summary = summary
        lead.conversation_summary_updated_at = datetime.now(timezone.utc)
        await db.flush()
        log.info(
            "lead.conversation_summary.written",
            lead_id=str(lead.id),
            forced=force,
        )
