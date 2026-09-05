"""Conversation sentiment scoring.

Owners can't read every transcript. This scores how the *customer* felt in a
given conversation so the inbox can surface the ones worth a human callback —
the caller who had to repeat themselves, or who booked and then soured.

Deliberately separate from ``summarize.py`` even though both make a one-shot
LLM call over a transcript: the summarizer sits on the booking path
(``booking_tools.create_booking``) and the end-of-call path (``vapi.py``), so a
failure there has real blast radius. Nothing here is on a write path — every
entry point swallows its errors and leaves stored state untouched.

Results are cached in ``conversations.state_json`` under ``STATE_KEY`` rather
than in dedicated columns, so this needs no migration. That is a deliberate
trade for display-only data; promoting it to real columns is a prerequisite for
filtering or aggregating on sentiment (see docs/BACKLOG.md).
"""

from __future__ import annotations

import structlog
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import UUID

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.agents.graph import _build_llm
from app.agents.summarize import _as_utc, build_transcript
from app.core.config import settings
from app.models import Conversation, Message

log = structlog.get_logger()

# Key the sentiment blob lives under inside conversations.state_json.
# Namespaced so it can never collide with the booking tools' keys in the same
# column (last_offered_slots, last_availability_intent).
STATE_KEY = "sentiment"


class ConversationSentiment(BaseModel):
    """One LLM-produced sentiment read of a customer conversation.

    Field descriptions are handed to the model as its output schema, so they're
    written as instructions to the model rather than as notes to us.
    """

    sentiment: Literal["positive", "neutral", "negative", "frustrated"] = Field(
        description=(
            "The customer's overall sentiment by the end of the conversation. "
            "'negative' is the default for an unhappy customer: they are "
            "displeased, but the receptionist did not cause it — a broken "
            "system, an unstated grievance, out of service area, price, or no "
            "suitable times. 'frustrated' is narrower and requires EVIDENCE in "
            "the customer's own messages that the receptionist handled them "
            "badly: they repeated information already given, were "
            "misunderstood, went in circles, or themselves asked for a human. "
            "Without such evidence, use 'negative', not 'frustrated'."
        )
    )
    score: int = Field(
        ge=0,
        le=100,
        description=(
            "Sentiment as a number from 0 to 100. 0 = very negative, "
            "50 = neutral, 100 = very positive. Must agree with the label."
        ),
    )
    reason: str = Field(
        description=(
            "One sentence naming the specific moment in the transcript that "
            "drove the score. Cite what actually happened; do not restate the "
            "label."
        )
    )


_SYSTEM_PROMPT = (
    "You score how the CUSTOMER felt during a conversation with a service "
    "business's AI receptionist. Score the customer's sentiment toward the "
    "business and the interaction — never the receptionist's tone, and never "
    "the severity of the customer's underlying problem. A customer with an "
    "urgent breakdown who gets fast, clear help is POSITIVE: judge the service "
    "they received, not the trouble they called about.\n\n"
    "Separate dissatisfaction the receptionist DID NOT cause from "
    "dissatisfaction it DID. An unhappy customer is NEGATIVE by default — "
    "their equipment is broken, they won't say what's wrong, we don't cover "
    "their area, the price or the available times don't work. The receptionist "
    "may have done everything right.\n\n"
    "Reserve FRUSTRATED for when the transcript shows the receptionist "
    "actually handled them badly: the customer repeated information they had "
    "already given, was misunderstood, went in circles, or asked for a human "
    "themselves. If you cannot point to a specific moment where the "
    "receptionist failed them, it is NEGATIVE, not FRUSTRATED.\n\n"
    "The receptionist offering to escalate, or saying a team member will "
    "follow up, is NOT evidence of frustration — that is the receptionist's "
    "choice, not the customer's complaint. Judge only what the customer said "
    "and did.\n\n"
    "Judge the conversation as it ended, not as it began."
)


async def _has_customer_message(db: AsyncSession, conversation_id: UUID) -> bool:
    """True when the customer actually said something in this conversation.

    Every conversation opens with the AI's greeting, so a visitor who loaded the
    widget and left still has a non-empty transcript. Those threads carry no
    customer sentiment to measure.
    """
    stmt = (
        select(Message.id)
        .where(
            Message.conversation_id == conversation_id,
            Message.sender_type == "customer",
            Message.body != "",
        )
        .limit(1)
    )
    return (await db.execute(stmt)).scalar_one_or_none() is not None


async def score_conversation_sentiment(
    db: AsyncSession, conversation_id: UUID
) -> ConversationSentiment | None:
    """Score one conversation's customer sentiment from its message history.

    Returns ``None`` when there is no usable transcript or the LLM call fails —
    callers should treat that as "no score available" and leave any stored
    value alone.

    Does not persist; ``ensure_conversation_sentiment`` owns the write.
    """
    # Guard before the transcript build: a greeting-only thread has text in it
    # but nothing to score, and the model dutifully returns "neutral 50" for
    # every one — noise that buries the conversations that actually went wrong.
    if not await _has_customer_message(db, conversation_id):
        return None

    transcript = await build_transcript(db, conversation_id)
    if transcript is None:
        return None

    try:
        # Its own surface, not the chat agent's: no tool routing, no persona to
        # hold, a few structured fields out. Tuned independently of chat and
        # voice via settings.background_model (tasks/lessons.md L3).
        llm = _build_llm(model=settings.background_model).with_structured_output(
            ConversationSentiment
        )
        result = await llm.ainvoke(
            [
                SystemMessage(content=_SYSTEM_PROMPT),
                HumanMessage(content=f"Transcript:\n{transcript}"),
            ]
        )
    except Exception as exc:
        log.warning(
            "score_conversation_sentiment.llm_error",
            conversation_id=str(conversation_id),
            error=str(exc),
        )
        return None

    if not isinstance(result, ConversationSentiment):
        # with_structured_output normally returns the parsed model, but degrades
        # to a raw dict on some provider/parser combinations. Don't trust an
        # unvalidated shape into the database.
        log.warning(
            "score_conversation_sentiment.unexpected_result",
            conversation_id=str(conversation_id),
            result_type=type(result).__name__,
        )
        return None
    return result


def _parse_stamp(raw: Any) -> datetime | None:
    """Parse the ISO-8601 ``updated_at`` previously written into state_json.

    Returns ``None`` for anything unparseable, so a corrupt or hand-edited blob
    triggers a rescore instead of raising.
    """
    if not isinstance(raw, str):
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


async def _latest_message_timestamp(db: AsyncSession, conversation_id: UUID) -> datetime | None:
    """Return the created_at of the newest Message in this conversation."""
    stmt = (
        select(Message.created_at)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at.desc())
        .limit(1)
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def ensure_conversation_sentiment(
    db: AsyncSession, conv: Conversation, force: bool = False
) -> None:
    """Populate the sentiment blob in ``conv.state_json`` when missing or stale.

    Freshness rule, mirroring ``ensure_lead_summary``:
      * ``force=True`` → always rescore.
      * No stored sentiment → score.
      * A Message is newer than the stored ``updated_at`` → rescore. This is
        what makes the "customer books, then keeps talking and sours" case
        self-heal the next time the conversation is opened.
      * Otherwise → skip, with no LLM call.

    Errors during scoring are swallowed so this can never fail the request that
    triggered it.
    """
    stored = (conv.state_json or {}).get(STATE_KEY)
    should_score = force or not stored
    if not should_score:
        latest = _as_utc(await _latest_message_timestamp(db, conv.id))
        stamped_raw = stored.get("updated_at") if isinstance(stored, dict) else None
        # Normalize both sides to UTC-aware: SQLite (used in tests) strips
        # tzinfo on read, and comparing naive to aware raises TypeError.
        stamped = _as_utc(_parse_stamp(stamped_raw))
        if latest and (stamped is None or latest > stamped):
            should_score = True

    if not should_score:
        return

    result = await score_conversation_sentiment(db, conv.id)
    if result is None:
        return

    # Reassign the whole dict rather than mutating in place. SQLAlchemy does not
    # track in-place mutation of a JSONB dict, so a mutate-only write is
    # silently dropped — the exact failure mode recorded in tasks/lessons.md L17
    # against this same column. The explicit flush is part of that fix.
    state = dict(conv.state_json or {})
    state[STATE_KEY] = {
        "label": result.sentiment,
        "score": result.score,
        "reason": result.reason,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    prior_updated_at = conv.updated_at
    conv.state_json = state
    # Pin updated_at to its previous value instead of letting TimestampMixin's
    # server-side `onupdate` fire. Two reasons, both real:
    #   1. The inbox is sorted by updated_at (conversations.py:40). Sentiment is
    #      a *derived read*, not customer activity — without this, merely
    #      opening a conversation jumps it to the top of the owner's inbox.
    #   2. Assigning the column explicitly also stops SQLAlchemy expiring it.
    #      An expired updated_at gets lazy-loaded during response serialization,
    #      outside the async greenlet, which 500s the endpoint *after* the write
    #      succeeded (tasks/lessons.md L19).
    # flag_modified is required, not decorative: assigning a column its existing
    # value produces no history change, so SQLAlchemy leaves it out of the UPDATE
    # and the onupdate fires anyway. Forcing it dirty puts an explicit
    # `updated_at = <prior>` in the SET clause, which wins over onupdate.
    conv.updated_at = prior_updated_at
    flag_modified(conv, "updated_at")
    await db.flush()
    log.info(
        "conversation.sentiment.written",
        conversation_id=str(conv.id),
        label=result.sentiment,
        score=result.score,
        forced=force,
    )
