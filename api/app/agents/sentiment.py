"""Conversation sentiment scoring.

Owners can't read every transcript. This scores how the *customer* felt in a
given conversation, so the inbox can show at a glance which threads ended badly.

Scope is deliberately narrow: this answers "how did the customer feel", and
nothing else. Whether a human needs to call the customer back is a separate,
explicit state on the conversation (``escalation_status``), written by the
``handoff_to_human`` tool while the conversation is still live — not inferred
from a label here. An earlier version of this module carried a fourth label,
``frustrated``, meant to mark "the receptionist handled them badly"; it loaded
two different questions onto one axis and needed most of the system prompt to
arbitrate between them. It was removed in favour of the split.

Deliberately separate from ``summarize.py`` even though both make a one-shot
LLM call over a transcript: the summarizer sits on the booking path
(``booking_tools.create_booking``) and the end-of-call path (``vapi.py``), so a
failure there has real blast radius. Nothing here is on a write path — every
entry point swallows its errors and leaves stored state untouched.

Results are cached in ``conversations.state_json`` under ``STATE_KEY`` rather
than in dedicated columns, so this needs no migration. That is a deliberate
trade for display-only data; promoting it to real columns is a prerequisite for
filtering or aggregating on sentiment (see docs/BACKLOG.md).

Each cached blob is stamped with ``SENTIMENT_PROMPT_VERSION``, and the freshness gate
treats a version mismatch as stale. That is what retires labels produced by an
older prompt — notably the removed ``frustrated`` — without a data migration:
they rescore lazily when a conversation is opened, and
``scripts/backfill_sentiment.py`` forces the rest. Until a row is rescored its
stored label still renders, harmlessly: ``ConversationSentimentRead.label`` is
typed ``str | None`` and the frontend's ``sentimentPresentation`` falls back to
unstyled for a label it doesn't recognize.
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

# Versions this module's scoring prompt (_SYSTEM_PROMPT below and the
# ConversationSentiment field descriptions) — NOT the receptionist's prompt in
# concierge.j2. The two are unrelated: rewriting how the agent talks to customers
# doesn't invalidate a stored read of a conversation that already happened, but
# redefining what "negative" means invalidates every label ever written.
#
# Bump only when the same transcript would now get a different label: the label set
# changes, or a label's definition does. A typo fix or a reworded sentence that
# means the same thing must NOT bump it — every bump re-scores the whole corpus at
# one billable LLM call per conversation.
#
# Stamped onto every cached blob; the freshness gate treats a mismatch as stale, so
# a real change re-scores lazily on its own instead of leaving two prompt
# generations mixed together with no way to tell them apart (the mess described in
# docs/BACKLOG.md, where half a corpus was re-scored by hand and half wasn't).
#
# Not captured here: the model itself (settings.background_model). Switching
# LLM_PROVIDER between openai and anthropic also changes how a transcript scores,
# and this constant won't notice. Bump manually if that ever matters.
#   1 -> four labels, positive|neutral|negative|frustrated (retired 2026-09-26)
#   2 -> three labels; "needs a human" moved to conversations.escalation_status
SENTIMENT_PROMPT_VERSION = 2


class ConversationSentiment(BaseModel):
    """One LLM-produced sentiment read of a customer conversation.

    Field descriptions are handed to the model as its output schema, so they're
    written as instructions to the model rather than as notes to us.
    """

    sentiment: Literal["positive", "neutral", "negative"] = Field(
        description=(
            "The customer's overall sentiment by the end of the conversation. "
            "'positive' — they got what they needed. 'neutral' — transactional, "
            "no strong feeling either way. 'negative' — they were unhappy by the "
            "end, whatever the cause. Judge only how the customer felt; do not "
            "consider whether a human should follow up, which is recorded "
            "separately."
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
    "business's AI receptionist.\n\n"
    "Score the customer's sentiment toward the business and the interaction — "
    "never the receptionist's tone, and never the severity of the customer's "
    "underlying problem. A customer with an urgent breakdown who gets fast, "
    "clear help is POSITIVE: judge the service they received, not the trouble "
    "they called about.\n\n"
    "Judge the conversation as it ended, not as it began. A rough start that "
    "ends with the customer satisfied is POSITIVE; a smooth start that ends "
    "with them giving up is NEGATIVE.\n\n"
    "Score only the customer's feeling. Whether anyone needs to call this "
    "customer back is recorded elsewhere and is not your concern — in "
    "particular, the receptionist offering to escalate or saying a team member "
    "will follow up is not by itself a negative signal."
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
      * The stored ``prompt_version`` differs from ``SENTIMENT_PROMPT_VERSION`` → rescore.
        A label is only meaningful against the prompt that produced it, so a
        prompt change invalidates the cache rather than leaving two generations
        of labels side by side.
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
        # A blob written before versioning existed has no key at all, which
        # compares unequal and so rescores — the intended behaviour.
        stored_version = stored.get("prompt_version") if isinstance(stored, dict) else None
        if stored_version != SENTIMENT_PROMPT_VERSION:
            should_score = True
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
        "prompt_version": SENTIMENT_PROMPT_VERSION,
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
