"""A customer's email reaches the AI: thread it, answer it, and hold the answer for approval.

Customers reply to campaign emails (Contacts M6) and to the AI's own email
answers. Resend receives the reply at reply+<token>@CUSTOMER_EMAIL_DOMAIN and
calls `POST /api/v1/email/inbound`; the router fetches the email and hands it
to `handle_received_email` in the background.

Steps (each one can end it, logged):
1. Ours and authentic: sent to a reply address of a known business, and
   Resend proved the sender (DKIM or DMARC passed), so nobody can write in
   someone else's name.
2. Not seen before (a retried webhook carries the same Resend id).
3. The contact: matched by email, or created (source "conversation").
4. The conversation: their latest email thread with the business from the
   last 30 days, or a new one (channel "email").
5. An unsubscribe request ("stop emailing me") puts them on the unsubscribe
   list, and the AI doesn't answer: answering would be more of what they
   asked us to stop. The owner still sees it in the Inbox.
6. Otherwise the AI writes an answer, the same agent as web chat with an
   email note. While the business's "approve AI email replies" setting is on
   (the default, PRD §11 owner-approval), the answer is saved as a draft on
   the conversation and the owner is alerted; the owner sends or edits it
   from the Inbox. With it off, the answer goes out at once.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.agents.graph import run_chat_turn
from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.models import Business, Conversation, Customer, Message
from app.services.customer_email import (
    ReceivedEmail,
    business_for_reply_token,
    record_unsubscribe,
    reply_token_from_recipients,
    send_customer_email,
    strip_quoted_reply,
)
from app.services.owner_notifications import notify_owner

log = structlog.get_logger()

# settings_json key: whether the AI's email answers wait for the owner. Default on.
EMAIL_APPROVAL_KEY = "email_replies_need_approval"
# conversations.state_json key holding email threading and the pending draft.
EMAIL_STATE_KEY = "email"
# How long an email thread stays open for a new email from the same person.
THREAD_WINDOW = timedelta(days=30)
# Longest customer email the AI reads, in characters (a pasted novel or a
# forwarded chain shouldn't run up the model bill).
MAX_EMAIL_CHARS = 8000

# A reply asking us to stop: unsubscribe them and don't answer.
_STOP_REQUEST_RE = re.compile(
    r"\b(unsubscribe|stop (e-?mailing|sending|contacting|messaging)|remove me|take me off"
    r"|(don'?t|do not) (e-?mail|contact|send)|no more e-?mails?)\b",
    re.IGNORECASE,
)

# Appended to the receptionist's prompt for an email answer. The greeting and
# sign-off are added in code (format_email_answer), not left to the model: a
# live check on 2026-11-16 showed it skipping them about half the time.
EMAIL_CHANNEL_NOTE = (
    "CHANNEL: EMAIL. The customer emailed the business; your reply is sent back as the "
    "body of an email. Write only the body: no greeting line and no sign-off (both are "
    "added for you), plain text with no markdown. Keep it short and friendly. Never say "
    "you will text or call them unless they asked for it. If they want to book, follow "
    "the booking rules as you would in web chat (a booking link goes in the email)."
)

# A greeting or sign-off line the model added anyway, removed before ours are added.
_GREETING_RE = re.compile(
    r"^(hi|hello|hey|dear|good (morning|afternoon|evening))\b[^\n]{0,60}[,!]?$", re.IGNORECASE
)
_SIGNOFF_RE = re.compile(
    r"^(best|best regards|regards|kind regards|thanks|thank you|thanks again|cheers|sincerely|warmly)[,!.]?$",
    re.IGNORECASE,
)
# Markdown the model sometimes uses in chat: bold/italic markers and heading hashes.
_MARKDOWN_RE = re.compile(r"(\*\*|__|^#{1,6}\s+)", re.MULTILINE)


def format_email_answer(answer: str, first_name: str | None, business_name: str) -> str:
    """Turn the AI's answer into an email body: greeting, plain text, signature.

    Strips markdown and any greeting or sign-off the model added, then wraps
    it as "Hi <first name>," (or "Hi,") ... "<business name>".
    """
    lines = _MARKDOWN_RE.sub("", answer).strip().splitlines()
    while lines and (not lines[0].strip() or _GREETING_RE.match(lines[0].strip())):
        lines.pop(0)
    while lines and (
        not lines[-1].strip()
        or _SIGNOFF_RE.match(lines[-1].strip())
        or lines[-1].strip().lower() == business_name.strip().lower()
    ):
        lines.pop()
    greeting = f"Hi {first_name}," if first_name else "Hi,"
    return f"{greeting}\n\n" + "\n".join(lines).strip() + f"\n\n{business_name}"


def email_replies_need_approval(business: Business) -> bool:
    """Whether the AI's email answers wait for the owner. On unless the owner turned it off."""
    value = (business.settings_json or {}).get(EMAIL_APPROVAL_KEY)
    return value is not False


def is_stop_request(text: str) -> bool:
    """Whether an email asks us to stop emailing (in any common wording)."""
    return bool(_STOP_REQUEST_RE.search(text))


def reply_subject(subject: str) -> str:
    """'Re: <subject>', without stacking 'Re: Re:'."""
    clean = subject.strip() or "Your message"
    return clean if clean.lower().startswith("re:") else f"Re: {clean}"


async def _find_or_create_contact(
    db: AsyncSession, business_id: Any, email: ReceivedEmail
) -> Customer:
    """The contact with this email address, or a new one (named from the From header)."""
    existing = (
        (
            await db.execute(
                select(Customer)
                .where(Customer.business_id == business_id, Customer.email == email.sender)
                .order_by(Customer.created_at)
            )
        )
        .scalars()
        .first()
    )
    if existing is not None:
        return existing
    customer = Customer(business_id=business_id, name=email.sender_name, email=email.sender)
    db.add(customer)
    await db.flush()
    return customer


async def _thread_for(db: AsyncSession, customer: Customer, now: datetime) -> Conversation:
    """Their latest email conversation from the last THREAD_WINDOW, or a new one."""
    recent = (
        (
            await db.execute(
                select(Conversation)
                .where(
                    Conversation.business_id == customer.business_id,
                    Conversation.customer_id == customer.id,
                    Conversation.channel == "email",
                    Conversation.created_at >= now - THREAD_WINDOW,
                )
                .order_by(Conversation.created_at.desc())
            )
        )
        .scalars()
        .first()
    )
    if recent is not None:
        return recent
    conversation = Conversation(
        business_id=customer.business_id,
        customer_id=customer.id,
        channel="email",
        status="open",
        state_json={},
    )
    db.add(conversation)
    await db.flush()
    return conversation


def set_email_state(conversation: Conversation, **values: Any) -> dict[str, Any]:
    """Update the conversation's email state (threading, draft) and return it."""
    state = dict(conversation.state_json or {})
    email_state = dict(state.get(EMAIL_STATE_KEY) or {})
    email_state.update(values)
    state[EMAIL_STATE_KEY] = email_state
    conversation.state_json = state
    flag_modified(conversation, "state_json")
    return email_state


async def handle_received_email(email: ReceivedEmail, now: datetime | None = None) -> str:
    """Process one received customer email end to end, in its own session.

    Args:
        email: As fetched from Resend.
        now: The current time (tests pass a fixed one).

    Returns:
        What happened, for logs and tests: not_ours | unproven | duplicate |
        unsubscribed | drafted | sent | send_failed | ai_failed | empty.
    """
    now = now or datetime.now(UTC)
    token = reply_token_from_recipients(email.recipients)
    if token is None:
        log.info("email_inbound.not_ours", email_id=email.id)
        return "not_ours"
    if not email.proven:
        # Without DKIM or DMARC, anyone could write in a customer's name.
        log.warning(
            "email_inbound.unproven_sender", email_id=email.id, dkim=email.dkim, dmarc=email.dmarc
        )
        return "unproven"
    async with AsyncSessionLocal() as db:
        outcome = await _handle(db, email, token, now)
        await db.commit()
    log.info("email_inbound.handled", email_id=email.id, outcome=outcome)
    return outcome


async def _handle(db: AsyncSession, email: ReceivedEmail, token: str, now: datetime) -> str:
    """The steps after the cheap checks; see the module docstring."""
    business = await business_for_reply_token(db, token)
    if business is None or not email.sender:
        return "not_ours"
    if (
        await db.execute(select(Message.id).where(Message.external_id == email.id))
    ).first() is not None:
        return "duplicate"

    customer = await _find_or_create_contact(db, business.id, email)
    conversation = await _thread_for(db, customer, now)
    body = strip_quoted_reply(email.text)[:MAX_EMAIL_CHARS]
    prior = list(
        (
            await db.execute(
                select(Message)
                .where(Message.conversation_id == conversation.id)
                .order_by(Message.created_at)
            )
        ).scalars()
    )
    db.add(
        Message(
            conversation_id=conversation.id,
            direction="in",
            sender_type="customer",
            body=body,
            external_id=email.id,
        )
    )
    conversation.status = "open"
    set_email_state(
        conversation,
        subject=email.subject,
        last_inbound_message_id=email.message_id,
        address=email.sender,
    )
    await db.flush()

    if not body.strip():
        return "empty"
    if is_stop_request(body):
        await record_unsubscribe(db, business.id, email.sender, "reply")
        return "unsubscribed"

    who = customer.name or email.sender
    first_name = (customer.name or "").split()[0] if customer.name else None
    link = f"{settings.frontend_base_url.rstrip('/')}/inbox/{conversation.id}"
    try:
        answer = await run_chat_turn(
            business_id=str(business.id),
            conversation_id=str(conversation.id),
            user_message=body,
            prior_messages=prior,
            db=db,
            source="email",
            channel_note=EMAIL_CHANNEL_NOTE,
        )
    except Exception as exc:
        # The email is saved either way (Resend was already told "got it"); the
        # owner answers it by hand.
        log.error("email_inbound.ai_failed", conversation_id=str(conversation.id), error=str(exc))
        await notify_owner(
            db,
            business,
            "lead",
            f"{business.name}: new email from {who}. The AI couldn't draft a reply; please answer: {link}",
            conversation_id=str(conversation.id),
        )
        return "ai_failed"
    answer = format_email_answer(answer, first_name, business.name)
    if email_replies_need_approval(business):
        set_email_state(conversation, draft=answer, draft_created_at=now.isoformat())
        await db.flush()
        await notify_owner(
            db,
            business,
            "lead",
            f"{business.name}: new email from {who}. The AI drafted a reply for you to send: {link}",
            conversation_id=str(conversation.id),
        )
        return "drafted"
    result = await send_customer_email(
        db,
        business,
        email.sender,
        reply_subject(email.subject),
        answer,
        in_reply_to=email.message_id,
    )
    if result.status != "sent":
        # Keep it as a draft so nothing is lost; the owner can send it.
        set_email_state(
            conversation, draft=answer, draft_created_at=now.isoformat(), send_error=result.status
        )
        await db.flush()
        return "send_failed"
    db.add(Message(conversation_id=conversation.id, direction="out", sender_type="ai", body=answer))
    await db.flush()
    return "sent"


async def send_draft(
    db: AsyncSession,
    business: Business,
    conversation: Conversation,
    body: str,
    sender_name: str | None,
) -> str:
    """Send the owner-approved (possibly edited) answer on an email conversation.

    Args:
        db: The session; the caller commits.
        business: The conversation's business.
        conversation: An email conversation.
        body: The text to send (the draft, or the owner's edit of it).
        sender_name: The team member's name or email, recorded on the message.

    Returns:
        SendResult.status ("sent", or why not). On "sent" the draft is cleared
        and the message saved: as the AI's if unchanged, as the owner's if edited.
    """
    email_state = dict((conversation.state_json or {}).get(EMAIL_STATE_KEY) or {})
    address = email_state.get("address")
    if not address:
        return "no_address"
    result = await send_customer_email(
        db,
        business,
        address,
        reply_subject(email_state.get("subject") or ""),
        body,
        in_reply_to=email_state.get("last_inbound_message_id"),
    )
    if result.status != "sent":
        return result.status
    edited = body.strip() != (email_state.get("draft") or "").strip()
    db.add(
        Message(
            conversation_id=conversation.id,
            direction="out",
            sender_type="owner" if edited else "ai",
            sender_name=sender_name if edited else None,
            body=body,
        )
    )
    set_email_state(conversation, draft=None, draft_created_at=None, send_error=None)
    await db.flush()
    return "sent"
