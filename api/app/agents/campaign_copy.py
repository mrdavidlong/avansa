"""The AI drafts a campaign email from the owner's one-line goal (Contacts M6).

The owner always sees and edits the draft before anything is sent; this only
saves them the blank page. One structured call on the background model, like
sentiment and caller types. The greeting and the legal footer are added at
send time (app/services/campaigns.py), so the draft is the middle only.
"""

from __future__ import annotations

import structlog
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from app.agents.graph import _build_llm
from app.core.config import settings
from app.models import Business

log = structlog.get_logger()


class CampaignCopy(BaseModel):
    """A drafted campaign email. Field descriptions are the model's instructions."""

    subject: str = Field(
        description="A short, specific subject line, under 60 characters, no emoji, no ALL CAPS."
    )
    body: str = Field(
        description=(
            "The email's message, 60 to 140 words of plain text. No greeting line and no "
            "sign-off or footer (those are added automatically). Friendly and specific to "
            "the business; one clear ask, usually to reply to this email to book."
        )
    )


_SYSTEM_PROMPT = (
    "You write short marketing emails for a small local service business to send to its "
    "own past customers and leads. Write like the owner would: plain, warm, specific, no "
    "hype, no exclamation marks in a row, no made-up discounts, prices, dates or "
    "guarantees unless the owner's goal states them. Replies to the email go to the "
    "business's AI receptionist, which can answer questions and book, so ask people to "
    "reply to book."
)


class CampaignCopyError(Exception):
    """The model didn't produce a draft (an error or an unexpected shape)."""


async def draft_campaign_copy(business: Business, goal: str) -> CampaignCopy:
    """Draft a subject and message for the owner's goal.

    Args:
        business: Whose email it is (its name and vertical shape the wording).
        goal: The owner's words, e.g. "remind people it's furnace tune-up season".

    Returns:
        The draft.

    Raises:
        CampaignCopyError: the model failed; the owner writes it themselves.
    """
    try:
        llm = _build_llm(model=settings.background_model).with_structured_output(CampaignCopy)
        result = await llm.ainvoke(
            [
                SystemMessage(content=_SYSTEM_PROMPT),
                HumanMessage(
                    content=f"Business: {business.name} ({business.vertical}).\nThe owner's goal: {goal.strip()}"
                ),
            ]
        )
    except Exception as exc:
        log.warning("campaign_copy.llm_error", business_id=str(business.id), error=str(exc))
        raise CampaignCopyError(str(exc)) from exc
    if not isinstance(result, CampaignCopy):
        raise CampaignCopyError(f"unexpected result {type(result).__name__}")
    return result
