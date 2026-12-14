"""Limits on the public web chat (app/services/chat_limits.py), with no real AI calls.

Planned cases: each limit exactly at and one past its edge; a huge message; what is saved;
messages that mustn't count (another business's, yesterday's, the AI's own); a business with
no phone number; a chat a person has taken over, which has no limits.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Business, Conversation, Message
from app.services import chat_limits
from tests.test_api_chat import (  # noqa: F401  (pytest finds the fixtures by name)
    BUSINESS_ID,
    STUB_REPLY,
    RecordedTurn,
    client,
    seed_business,
    stub_agent,
)

pytestmark = pytest.mark.asyncio

EMERGENCY_WORDS = "call 911"


@pytest.fixture(autouse=True)
def small_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Limits small enough to reach in a test: 20 characters, 3 per chat, 5 per day."""
    monkeypatch.setattr(chat_limits, "MAX_MESSAGE_CHARS", 20)
    monkeypatch.setattr("app.api.v1.chat.MAX_MESSAGE_CHARS", 20)
    monkeypatch.setattr(chat_limits, "MAX_MESSAGES_PER_CHAT", 3)
    monkeypatch.setattr(chat_limits, "MAX_MESSAGES_PER_BUSINESS_PER_DAY", 5)


async def _send(client: AsyncClient, text: str, conversation_id: str | None = None) -> dict:
    """Send one customer message and return the endpoint's answer."""
    response = await client.post(
        "/api/v1/chat/message",
        json={"business_id": BUSINESS_ID, "message": text, "conversation_id": conversation_id},
    )
    assert response.status_code == 200
    return response.json()


async def _earlier_messages(
    db: AsyncSession,
    count: int,
    *,
    business_id: uuid.UUID | None = None,
    sender: str = "customer",
    age: timedelta = timedelta(hours=1),
) -> Conversation:
    """Save ``count`` messages in one other chat, sent ``age`` ago."""
    conversation = Conversation(
        business_id=business_id or uuid.UUID(BUSINESS_ID), channel="chat", status="open"
    )
    db.add(conversation)
    await db.flush()
    for _ in range(count):
        db.add(
            Message(
                conversation_id=conversation.id,
                direction="in" if sender == "customer" else "out",
                sender_type=sender,
                body="hi",
                created_at=datetime.now(UTC) - age,
            )
        )
    await db.flush()
    return conversation


@pytest.mark.parametrize(
    ("length", "is_answered"),
    [
        pytest.param(20, True, id="exactly-at-the-limit"),
        pytest.param(21, False, id="one-over"),
        pytest.param(100_000, False, id="huge"),
    ],
)
async def test_message_length(
    client: AsyncClient,
    seed_business: Business,
    stub_agent: list[RecordedTurn],
    db: AsyncSession,
    length: int,
    is_answered: bool,
) -> None:
    """A message over the limit gets a fixed "please shorten it" reply with no AI call,
    and only its start is saved, so later messages don't resend it all to the AI."""
    answer = await _send(client, "x" * length)

    assert len(stub_agent) == int(is_answered)
    assert (answer["reply"] == STUB_REPLY) is is_answered
    assert (EMERGENCY_WORDS in answer["reply"]) is not is_answered
    saved = await db.scalar(select(Message.body).where(Message.sender_type == "customer"))
    assert saved == "x" * min(length, 20)


async def test_messages_per_chat(
    client: AsyncClient, seed_business: Business, stub_agent: list[RecordedTurn], db: AsyncSession
) -> None:
    """Messages 1 to 3 are answered; the 4th gets the phone number and no AI call, and
    that reply is saved. A new chat starts fresh."""
    seed_business.business_phone = "+14255550100"
    await db.flush()
    conversation_id = None
    for text in ["one", "two", "three"]:
        answer = await _send(client, text, conversation_id)
        conversation_id = answer["conversation_id"]
        assert answer["reply"] == STUB_REPLY

    over = await _send(client, "I smell gas", conversation_id)
    assert len(stub_agent) == 3
    assert "425" in over["reply"]
    assert EMERGENCY_WORDS in over["reply"]
    saved = await db.get(Message, uuid.UUID(over["message_ids"][-1]))
    assert saved is not None
    assert saved.body == over["reply"]

    assert (await _send(client, "new chat"))["reply"] == STUB_REPLY


@pytest.mark.parametrize(
    ("earlier", "is_answered"),
    [
        pytest.param({"count": 4}, True, id="fifth-today"),
        pytest.param({"count": 5}, False, id="sixth-today"),
        pytest.param({"count": 5, "age": timedelta(hours=25)}, True, id="yesterdays-dont-count"),
        pytest.param({"count": 5, "sender": "ai"}, True, id="ai-replies-dont-count"),
    ],
)
async def test_messages_per_business_per_day(
    client: AsyncClient,
    seed_business: Business,
    stub_agent: list[RecordedTurn],
    db: AsyncSession,
    earlier: dict,
    is_answered: bool,
) -> None:
    """All of a business's chats share a limit over the last 24 hours. This business has no
    phone number, so the reply says to contact it directly."""
    await _earlier_messages(db, **earlier)

    answer = await _send(client, "hello")

    assert len(stub_agent) == int(is_answered)
    assert ("contact us directly" in answer["reply"]) is not is_answered


async def test_another_business_is_not_affected(
    client: AsyncClient, seed_business: Business, stub_agent: list[RecordedTurn], db: AsyncSession
) -> None:
    """One business using up its day doesn't limit another's chat."""
    other = Business(
        id=uuid.uuid4(), name="Busy Dental", timezone="America/Los_Angeles", vertical="dental"
    )
    db.add(other)
    await db.flush()
    await _earlier_messages(db, 50, business_id=other.id)

    assert (await _send(client, "hello"))["reply"] == STUB_REPLY


async def test_no_limit_while_a_person_is_answering(
    client: AsyncClient, seed_business: Business, stub_agent: list[RecordedTurn], db: AsyncSession
) -> None:
    """Someone from the team took over a chat already past its limit: the customer's
    message goes to them, with no automatic reply."""
    conversation = await _earlier_messages(db, 10)
    conversation.taken_over_by = "Tom"
    await db.flush()

    answer = await _send(client, "still there?", str(conversation.id))

    assert answer["reply"] is None
    assert answer["human"] == "Tom"
    assert stub_agent == []
