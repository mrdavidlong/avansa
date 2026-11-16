"""Caller-type classification: was this conversation a real contact, or noise?

Only about 38% of answered home-service calls are leads (Invoca 2026). Now
that every call creates a contact (Contacts M1), robocalls, SEO pitches and
wrong numbers would fill the Contacts page. After each conversation a
background LLM call labels it with one of `CALLER_TYPES`; the Contacts page
hides people whose conversations are all non-contact types
(docs/plans/contacts-and-campaigns.md, M2).

Kept separate from `sentiment.py` on purpose: that module answers only "how
did the customer feel", and its docstring explains why mixing questions onto
one prompt went badly. Same shape, though: one structured LLM call on the
background model, never on a write path that matters, errors swallowed and
logged, so a failed classification just leaves the conversation unclassified,
which the page treats as a real contact.

When it runs:
- **Calls**: at Vapi's end-of-call report (`api/v1/vapi.py`), with the full transcript.
- **Web chats**: 30 minutes after the last message, through the scheduler
  (`app/services/caller_type_jobs.py`), since a chat has no clear end.
"""

from __future__ import annotations

from typing import Literal
from uuid import UUID

import structlog
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.graph import _build_llm
from app.agents.sentiment import _has_customer_message
from app.agents.summarize import build_transcript
from app.core.config import settings
from app.models import Conversation

log = structlog.get_logger()


class CallerTypeRead(BaseModel):
    """The classifier's answer. Field descriptions are the model's instructions."""

    caller_type: Literal[
        "prospect",
        "existing_customer",
        "spam",
        "vendor",
        "wrong_number",
        "job_seeker",
        "unsure",
    ] = Field(
        description=(
            "Who the person contacting the business was. "
            "'prospect': wants a service, a quote, or asks about services, prices, "
            "hours or the service area, even if they didn't book. "
            "'existing_customer': says the business has worked for them before, or "
            "calls about an earlier job, appointment or invoice. "
            "'spam': a robocall, a recorded message, a scam, or a survey. "
            "'vendor': selling something to the business (marketing, SEO, "
            "financing, supplies, listings) or pitching a partnership. "
            "'wrong_number': meant to reach a different person or business. "
            "'job_seeker': asking about a job or work at the business. "
            "'unsure': none of these clearly fits, or there's too little to tell."
        )
    )
    reason: str = Field(
        description=(
            "One short sentence citing what in the transcript decided it, "
            "e.g. 'Offered Google ranking services.'"
        )
    )


_SYSTEM_PROMPT = (
    "You read a conversation between a service business's AI receptionist and "
    "someone who called, texted or chatted, and classify who that person was.\n\n"
    "Be conservative. A label other than prospect, existing_customer or unsure "
    "hides the person from the business's contact list, so use spam, vendor, "
    "wrong_number or job_seeker only when the transcript clearly shows it. A "
    "short or unclear conversation from someone who might be a customer is "
    "'unsure', never 'spam'. A person asking about a service, however briefly, "
    "is a prospect."
)


async def classify_caller_type(db: AsyncSession, conversation_id: UUID) -> CallerTypeRead | None:
    """Classify one conversation from its transcript.

    Args:
        db: The session.
        conversation_id: The conversation to read.

    Returns:
        The classification, or None when there's nothing to classify (the
        customer never said anything, or no transcript) or the LLM call failed.
        Does not write anything; `ensure_conversation_caller_type` does.
    """
    # A greeting-only thread (the visitor opened the widget and left, or the
    # caller hung up before speaking) gives the model nothing to go on; it
    # would guess. Left unclassified, the person stays visible.
    if not await _has_customer_message(db, conversation_id):
        return None
    transcript = await build_transcript(db, conversation_id)
    if transcript is None:
        return None
    try:
        llm = _build_llm(model=settings.background_model).with_structured_output(CallerTypeRead)
        result = await llm.ainvoke(
            [
                SystemMessage(content=_SYSTEM_PROMPT),
                HumanMessage(content=f"Transcript:\n{transcript}"),
            ]
        )
    except Exception as exc:
        log.warning("caller_type.llm_error", conversation_id=str(conversation_id), error=str(exc))
        return None
    if not isinstance(result, CallerTypeRead):
        # Some provider/parser combinations hand back a raw dict; don't store an unvalidated shape.
        log.warning(
            "caller_type.unexpected_result",
            conversation_id=str(conversation_id),
            result_type=type(result).__name__,
        )
        return None
    return result


async def ensure_conversation_caller_type(db: AsyncSession, conv: Conversation) -> str | None:
    """Classify `conv` and store the result on it. Never raises.

    Called once per conversation at its end (a call's end-of-call report, a
    chat's quiet period), so it always re-classifies rather than checking
    freshness: the transcript at that moment is the full one.

    Args:
        db: The session; the caller commits.
        conv: The conversation.

    Returns:
        The stored caller type, or None when nothing was stored (no customer
        message, LLM failure, or a database error, which is logged).
    """
    try:
        result = await classify_caller_type(db, conv.id)
        if result is None:
            return None
        conv.caller_type = result.caller_type
        conv.caller_type_reason = result.reason
        await db.flush()
    except Exception as exc:
        log.warning("caller_type.store_error", conversation_id=str(conv.id), error=str(exc))
        return None
    log.info("caller_type.classified", conversation_id=str(conv.id), caller_type=result.caller_type)
    return result.caller_type
