"""Endpoint tests for /api/v1/conversations."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.main import app
from app.models import Business, Conversation, Customer, Lead, Message

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def seed_business(db: AsyncSession) -> Business:
    biz = Business(
        id=uuid.UUID("22222222-2222-2222-2222-222222222222"),
        name="Test HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
    )
    db.add(biz)
    await db.flush()
    return biz


@pytest_asyncio.fixture
async def client(db: AsyncSession) -> AsyncIterator[AsyncClient]:
    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield db

    app.dependency_overrides[get_db] = _override_db
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield ac
    finally:
        app.dependency_overrides.pop(get_db, None)


async def test_list_conversations_includes_summary_fields(
    client: AsyncClient, db: AsyncSession, seed_business: Business
) -> None:
    customer = Customer(
        id=uuid.uuid4(),
        business_id=seed_business.id,
        name="Robert Jones",
        phone="2061236622",
    )
    lead = Lead(id=uuid.uuid4(), business_id=seed_business.id, customer_id=customer.id)
    conversation = Conversation(
        id=uuid.uuid4(),
        business_id=seed_business.id,
        customer_id=customer.id,
        lead_id=lead.id,
        channel="phone",
        status="closed",
    )
    db.add_all([customer, lead, conversation])
    await db.flush()
    db.add(
        Message(
            conversation_id=conversation.id,
            direction="in",
            sender_type="customer",
            body="Thank you.",
        )
    )
    await db.flush()

    resp = await client.get("/api/v1/conversations")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    assert data[0]["customer_name"] == "Robert Jones"
    assert data[0]["customer_phone"] == "2061236622"
    assert data[0]["lead_id"] == str(lead.id)
    assert data[0]["latest_message_body"] == "Thank you."


async def test_list_conversations_skips_row_with_invalid_channel(
    client: AsyncClient, db: AsyncSession, seed_business: Business
) -> None:
    """A stale/bad `channel` value on one row must not 500 the whole list."""
    good = Conversation(
        id=uuid.uuid4(),
        business_id=seed_business.id,
        channel="chat",
        status="open",
    )
    bad = Conversation(
        id=uuid.uuid4(),
        business_id=seed_business.id,
        channel="web",  # outside ConversationRead's Literal["chat", "phone", "sms"]
        status="open",
    )
    db.add_all([good, bad])
    await db.flush()

    resp = await client.get("/api/v1/conversations")

    assert resp.status_code == 200
    ids = {row["id"] for row in resp.json()}
    assert ids == {str(good.id)}


async def test_list_conversations_shows_captured_name_without_a_customer(
    client: AsyncClient, db: AsyncSession, seed_business: Business
) -> None:
    """A name given without a phone reaches the Inbox instead of "Unknown customer"."""
    conv = Conversation(
        id=uuid.uuid4(),
        business_id=seed_business.id,
        channel="chat",
        status="open",
        captured_name="Tom",
    )
    db.add(conv)
    await db.flush()

    resp = await client.get("/api/v1/conversations")

    assert resp.status_code == 200
    row = next(r for r in resp.json() if r["id"] == str(conv.id))
    assert row["customer_name"] == "Tom"
    assert row["customer_id"] is None
    assert row["customer_phone"] is None


async def _seed_conversation_with_message(
    db: AsyncSession, business: Business, body: str = "Nobody called me back."
) -> Conversation:
    """A minimal open chat conversation with one customer message."""
    conversation = Conversation(
        id=uuid.uuid4(),
        business_id=business.id,
        channel="chat",
        status="open",
    )
    db.add(conversation)
    await db.flush()
    db.add(
        Message(
            conversation_id=conversation.id,
            direction="in",
            sender_type="customer",
            body=body,
        )
    )
    await db.flush()
    return conversation


async def test_get_conversation_scores_and_returns_sentiment(
    client: AsyncClient, db: AsyncSession, seed_business: Business, monkeypatch
) -> None:
    """Opening a conversation scores it lazily and surfaces it in the payload."""
    from app.agents import sentiment as sentiment_mod
    from app.agents.sentiment import ConversationSentiment

    conversation = await _seed_conversation_with_message(db, seed_business)

    async def _fake_score(_db, _conversation_id):
        return ConversationSentiment(
            sentiment="negative", score=21, reason="Customer was left waiting."
        )

    monkeypatch.setattr(sentiment_mod, "score_conversation_sentiment", _fake_score)

    resp = await client.get(f"/api/v1/conversations/{conversation.id}")

    assert resp.status_code == 200
    sentiment = resp.json()["sentiment"]
    assert sentiment["label"] == "negative"
    assert sentiment["score"] == 21
    assert sentiment["reason"] == "Customer was left waiting."
    assert sentiment["prompt_version"] == sentiment_mod.SENTIMENT_PROMPT_VERSION


async def test_get_conversation_survives_sentiment_failure(
    client: AsyncClient, db: AsyncSession, seed_business: Business, monkeypatch
) -> None:
    """A scoring failure must never break the inbox — 200 with no sentiment."""
    from app.agents import sentiment as sentiment_mod

    conversation = await _seed_conversation_with_message(db, seed_business)

    async def _boom(_db, _conversation_id):
        raise RuntimeError("provider exploded")

    monkeypatch.setattr(sentiment_mod, "score_conversation_sentiment", _boom)

    resp = await client.get(f"/api/v1/conversations/{conversation.id}")

    assert resp.status_code == 200
    assert resp.json()["sentiment"] is None


async def test_get_conversation_returns_owner_notifications(
    client: AsyncClient, db: AsyncSession, seed_business: Business, monkeypatch
) -> None:
    """The owner-alert trace is surfaced as a typed list; a partial legacy
    entry degrades to null fields instead of failing the page."""
    from app.agents import sentiment as sentiment_mod

    async def _no_score(_db, _conversation_id):
        return None

    monkeypatch.setattr(sentiment_mod, "score_conversation_sentiment", _no_score)
    conversation = await _seed_conversation_with_message(db, seed_business)
    conversation.state_json = {
        "owner_notifications": [
            {
                "event": "escalation",
                "to": "+12065551234",
                "status": "sent",
                "sid": "SM_test",
                "error": None,
                "sent_at": "2026-09-29T06:34:58+00:00",
            },
            {"event": "lead"},
        ]
    }
    await db.flush()

    resp = await client.get(f"/api/v1/conversations/{conversation.id}")

    assert resp.status_code == 200
    first, partial = resp.json()["owner_notifications"]
    assert first["event"] == "escalation"
    assert first["status"] == "sent"
    assert first["sent_at"].startswith("2026-09-29T06:34:58")
    assert partial == {
        "event": "lead",
        "to": None,
        "status": None,
        "sid": None,
        "error": None,
        "sent_at": None,
        "delivery_status": None,
        "delivery_error_code": None,
        "delivery_status_at": None,
        # Email fallback fields: absent on an old entry, so empty defaults.
        "fallback_channel": None,
        "fallback_to": [],
        "fallback_status": None,
        "fallback_error": None,
        "fallback_at": None,
    }


async def test_get_conversation_is_tenant_scoped(
    client: AsyncClient, db: AsyncSession, seed_business: Business
) -> None:
    """A conversation belonging to another business 404s and is never scored."""
    other = Business(
        id=uuid.uuid4(),
        name="Rival Plumbing",
        timezone="America/Los_Angeles",
        vertical="plumbing",
        plan="standard",
    )
    db.add(other)
    await db.flush()
    conversation = await _seed_conversation_with_message(db, other)

    resp = await client.get(f"/api/v1/conversations/{conversation.id}")

    assert resp.status_code == 404
    assert conversation.state_json.get("sentiment") is None


async def test_list_conversations_filters_by_escalation_status(
    client: AsyncClient, db: AsyncSession, seed_business: Business
) -> None:
    """?escalation_status=needs_review returns only flagged conversations."""
    flagged = await _seed_conversation_with_message(db, seed_business, body="Wants a callback.")
    flagged.escalation_status = "needs_review"
    flagged.escalation_trigger = "customer_requested"
    flagged.escalation_reason = "Wants a callback."
    unflagged = await _seed_conversation_with_message(db, seed_business, body="All good.")
    await db.flush()

    resp = await client.get("/api/v1/conversations", params={"escalation_status": "needs_review"})

    assert resp.status_code == 200
    ids = {row["id"] for row in resp.json()}
    assert ids == {str(flagged.id)}
    assert str(unflagged.id) not in ids


async def test_list_conversations_escalation_filter_is_tenant_scoped(
    client: AsyncClient, db: AsyncSession, seed_business: Business
) -> None:
    """A flagged conversation on another business must never leak into the filter."""
    other = Business(
        id=uuid.uuid4(),
        name="Rival Plumbing",
        timezone="America/Los_Angeles",
        vertical="plumbing",
        plan="standard",
    )
    db.add(other)
    await db.flush()
    other_flagged = await _seed_conversation_with_message(db, other, body="Escalated elsewhere.")
    other_flagged.escalation_status = "needs_review"
    other_flagged.escalation_trigger = "agent_judgment"
    await db.flush()

    resp = await client.get("/api/v1/conversations", params={"escalation_status": "needs_review"})

    assert resp.status_code == 200
    assert resp.json() == []


async def test_patch_conversation_marks_handled(
    client: AsyncClient, db: AsyncSession, seed_business: Business
) -> None:
    """Marking handled stamps escalation_handled_at and clears the review state."""
    conversation = await _seed_conversation_with_message(db, seed_business)
    conversation.escalation_status = "needs_review"
    conversation.escalation_trigger = "agent_judgment"
    conversation.escalation_reason = "Complaint about past work."
    await db.flush()

    resp = await client.patch(
        f"/api/v1/conversations/{conversation.id}", json={"escalation_status": "handled"}
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["escalation_status"] == "handled"
    assert body["escalation_handled_at"] is not None
    # The reason is display-only history, not cleared by resolving.
    assert body["escalation_reason"] == "Complaint about past work."


async def test_patch_conversation_reopen_clears_handled_at(
    client: AsyncClient, db: AsyncSession, seed_business: Business
) -> None:
    """Setting needs_review again (a fresh escalation) clears any prior handled stamp."""
    from datetime import UTC, datetime

    conversation = await _seed_conversation_with_message(db, seed_business)
    conversation.escalation_status = "handled"
    conversation.escalation_handled_at = datetime.now(UTC)
    await db.flush()

    resp = await client.patch(
        f"/api/v1/conversations/{conversation.id}", json={"escalation_status": "needs_review"}
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["escalation_status"] == "needs_review"
    assert body["escalation_handled_at"] is None


async def test_patch_conversation_rejects_bogus_status(
    client: AsyncClient, db: AsyncSession, seed_business: Business
) -> None:
    """A status outside the closed enum 422s rather than silently no-op'ing."""
    conversation = await _seed_conversation_with_message(db, seed_business)

    resp = await client.patch(
        f"/api/v1/conversations/{conversation.id}", json={"escalation_status": "ignored"}
    )

    assert resp.status_code == 422


async def test_patch_conversation_is_tenant_scoped(
    client: AsyncClient, db: AsyncSession, seed_business: Business
) -> None:
    """A conversation belonging to another business 404s rather than being patched."""
    other = Business(
        id=uuid.uuid4(),
        name="Rival Plumbing",
        timezone="America/Los_Angeles",
        vertical="plumbing",
        plan="standard",
    )
    db.add(other)
    await db.flush()
    conversation = await _seed_conversation_with_message(db, other)

    resp = await client.patch(
        f"/api/v1/conversations/{conversation.id}", json={"escalation_status": "handled"}
    )

    assert resp.status_code == 404
    await db.refresh(conversation)
    assert conversation.escalation_status is None
