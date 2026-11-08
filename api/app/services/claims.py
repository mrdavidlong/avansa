"""Claim links: one person taps "I'll take it" and the rest of the team stands down.

Why: an escalation alert goes to everyone at once, so without claiming, two
people call the same customer, or each assumes the other did
(docs/plans/escalation.md, "Claiming"). Each person's alert carries their
own link, which opens the escalation without a login and says who claimed.

Security: the token is 32 random bytes from `secrets`, so it can't be
guessed. Only its SHA-256 is stored. A link works only while its
escalation is open and for at most CLAIM_LINK_LIFETIME (matching the 7 days
transcripts are kept), and it only ever reaches its own conversation.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models import AlertRecipient, Business, Conversation, EscalationClaimLink

# How long a claim link works at most (it stops earlier once the escalation
# is handled). Matches the 7-day transcript retention.
CLAIM_LINK_LIFETIME = timedelta(days=7)
# Name recorded when the owner-login email fallback's link is used.
FALLBACK_CLAIMER_NAME = "Owner"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def claim_url(token: str) -> str:
    """The public page for a claim token, on the dashboard's domain."""
    return f"{settings.frontend_base_url.rstrip('/')}/c/{token}"


async def create_claim_link(
    db: AsyncSession,
    conversation: Conversation,
    recipient: AlertRecipient | None,
) -> str:
    """Make a new claim link for one person and one escalation; returns its URL.

    Args:
        db: Active session; the caller commits.
        conversation: The escalated conversation the link opens.
        recipient: Who it's for; None for the owner-login email fallback.

    Returns:
        The full URL. The token appears only here, never in the database.
    """
    token = secrets.token_urlsafe(32)
    db.add(
        EscalationClaimLink(
            business_id=conversation.business_id,
            conversation_id=conversation.id,
            recipient_id=recipient.id if recipient else None,
            recipient_name=recipient.name if recipient else FALLBACK_CLAIMER_NAME,
            token_hash=_hash(token),
            expires_at=datetime.now(UTC) + CLAIM_LINK_LIFETIME,
        )
    )
    await db.flush()
    return claim_url(token)


@dataclass(frozen=True)
class ResolvedClaim:
    """A claim token looked up: its link, conversation and business."""

    link: EscalationClaimLink
    conversation: Conversation
    business: Business

    @property
    def is_usable(self) -> bool:
        """True while the escalation is open and the link hasn't expired."""
        expires_at = self.link.expires_at
        if expires_at.tzinfo is None:  # SQLite returns naive UTC
            expires_at = expires_at.replace(tzinfo=UTC)
        return (
            expires_at > datetime.now(UTC)
            and self.conversation.escalation_status == "needs_review"
            and self.conversation.escalation_handled_at is None
        )


async def resolve(db: AsyncSession, token: str) -> ResolvedClaim | None:
    """Look up a claim token. None for an unknown token (or a blank one)."""
    if not token:
        return None
    link = await db.scalar(
        select(EscalationClaimLink).where(EscalationClaimLink.token_hash == _hash(token))
    )
    if link is None:
        return None
    conversation = await db.get(Conversation, link.conversation_id)
    business = await db.get(Business, link.business_id)
    if conversation is None or business is None or conversation.business_id != business.id:
        return None
    return ResolvedClaim(link, conversation, business)


ClaimStatus = Literal["claimed", "already_yours", "taken", "closed"]


@dataclass(frozen=True)
class ClaimResult:
    """What happened when someone tapped "I'll take it"."""

    status: ClaimStatus  # claimed (it's yours now) | already_yours | taken (someone else) | closed
    claimed_by: str | None  # who has it now


async def claim(db: AsyncSession, resolved: ResolvedClaim) -> ClaimResult:
    """Claim the escalation for the link's person, atomically.

    One UPDATE that only succeeds while nobody has claimed it, so when two
    people tap at the same moment exactly one wins and the other is told
    who did. The caller commits.

    Returns:
        "claimed" for the winner; "already_yours" when the same person taps
        again; "taken" (with the claimer's name) when someone else got
        there first; "closed" when the escalation was handled or the link
        expired.
    """
    if not resolved.is_usable:
        return ClaimResult("closed", resolved.conversation.escalation_claimed_by)
    name = resolved.link.recipient_name
    result = await db.execute(
        update(Conversation)
        .where(
            Conversation.id == resolved.conversation.id,
            Conversation.escalation_claimed_by.is_(None),
            Conversation.escalation_status == "needs_review",
        )
        .values(
            escalation_claimed_by=name,
            escalation_claimed_at=datetime.now(UTC),
            escalation_claimed_via=resolved.link.id,
        )
        .execution_options(synchronize_session=False)
    )
    await db.refresh(resolved.conversation)
    if result.rowcount == 1:
        return ClaimResult("claimed", name)
    claimed_by = resolved.conversation.escalation_claimed_by
    mine = resolved.conversation.escalation_claimed_via == resolved.link.id
    return ClaimResult("already_yours" if mine else "taken", claimed_by)
