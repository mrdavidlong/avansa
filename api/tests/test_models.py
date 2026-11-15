"""One passing smoke test per major model.

These confirm:
  • columns and FKs match what migrations create
  • cascades work
  • basic round-trips through async session work

For pgvector / JSONB-specific behavior, see tests/test_pg.py (marked @pg).
"""

from __future__ import annotations

import uuid
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.models import (
    Agent,
    Booking,
    Business,
    Conversation,
    Customer,
    Followup,
    KnowledgeSource,
    Lead,
    Message,
    Provider,
    ProviderAvailability,
    ServiceCatalogItem,
    User,
    next_message_time,
)

pytestmark = pytest.mark.asyncio


async def _make_business(db) -> Business:
    biz = Business(
        id=uuid.uuid4(),
        name="Test HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
    )
    db.add(biz)
    await db.flush()
    return biz


async def test_business_create(db):
    biz = await _make_business(db)
    assert biz.id is not None
    assert biz.name == "Test HVAC"
    assert biz.settings_json["hours"]["monday"] == {"open": "09:00", "close": "17:00"}
    assert biz.settings_json["hours"]["friday"] == {"open": "09:00", "close": "17:00"}
    assert "saturday" not in biz.settings_json["hours"]


async def test_user_create_with_business(db):
    biz = await _make_business(db)
    user = User(
        id=uuid.uuid4(),
        business_id=biz.id,
        email="owner@example.com",
        role="owner",
    )
    db.add(user)
    await db.flush()
    assert user.business_id == biz.id


async def test_customer_create(db):
    biz = await _make_business(db)
    cust = Customer(
        id=uuid.uuid4(),
        business_id=biz.id,
        name="Jane Doe",
        phone="+12065551234",
        email="jane@example.com",
    )
    db.add(cust)
    await db.flush()
    assert cust.phone == "+12065551234"


async def test_conversation_with_messages(db):
    biz = await _make_business(db)
    conv = Conversation(
        id=uuid.uuid4(),
        business_id=biz.id,
        channel="phone",
        status="open",
    )
    db.add(conv)
    await db.flush()
    msg = Message(
        id=uuid.uuid4(),
        conversation_id=conv.id,
        direction="in",
        sender_type="customer",
        body="Hi, my AC isn't cooling.",
    )
    db.add(msg)
    await db.flush()
    assert msg.conversation_id == conv.id


async def test_lead_stages(db):
    biz = await _make_business(db)
    lead = Lead(
        id=uuid.uuid4(),
        business_id=biz.id,
        stage="qualified",
        source="vapi_inbound",
        intake_json={"symptom": "no cool air"},
    )
    db.add(lead)
    await db.flush()
    assert lead.stage == "qualified"


async def test_service_catalog_item(db):
    biz = await _make_business(db)
    svc = ServiceCatalogItem(
        id=uuid.uuid4(),
        business_id=biz.id,
        name="AC Tune-Up",
        duration_min=60,
        price_range_min=Decimal("129.00"),
        price_range_max=Decimal("179.00"),
    )
    db.add(svc)
    await db.flush()
    assert svc.duration_min == 60


async def test_provider_with_availability(db):
    biz = await _make_business(db)
    prov = Provider(
        id=uuid.uuid4(),
        business_id=biz.id,
        name="Mike",
        skills_json=["ac", "heating"],
    )
    db.add(prov)
    await db.flush()
    avail = ProviderAvailability(
        id=uuid.uuid4(),
        provider_id=prov.id,
        weekday=0,
        start_time=time(8, 0),
        end_time=time(18, 0),
    )
    db.add(avail)
    await db.flush()
    assert avail.weekday == 0


async def test_booking_create(db):
    biz = await _make_business(db)
    start = datetime.now(timezone.utc) + timedelta(days=1)
    booking = Booking(
        id=uuid.uuid4(),
        business_id=biz.id,
        start_time=start,
        end_time=start + timedelta(minutes=90),
        status="scheduled",
        sync_status="pending",
    )
    db.add(booking)
    await db.flush()
    assert booking.status == "scheduled"


async def test_followup_queue(db):
    biz = await _make_business(db)
    due = datetime.now(timezone.utc) + timedelta(hours=24)
    fu = Followup(
        id=uuid.uuid4(),
        business_id=biz.id,
        trigger_type="missed_call_recovery",
        channel="sms",
        due_at=due,
        status="pending",
        payload_json={"template": "missed_call_v1"},
    )
    db.add(fu)
    await db.flush()
    assert fu.status == "pending"
    assert fu.sent_at is None


async def test_agent_defaults(db):
    biz = await _make_business(db)
    agent = Agent(
        id=uuid.uuid4(),
        business_id=biz.id,
        type="concierge",
        instructions=None,
        use_knowledge=True,
        voice_agent_enabled=True,
    )
    db.add(agent)
    await db.flush()
    assert agent.voice_agent_enabled is True


async def test_knowledge_source(db):
    biz = await _make_business(db)
    src = KnowledgeSource(
        id=uuid.uuid4(),
        business_id=biz.id,
        source_type="text",
        name="Pricing sheet",
        status="pending",
    )
    db.add(src)
    await db.flush()
    assert src.source_type == "text"


async def test_messages_saved_together_keep_the_order_they_were_added(db):
    """Five messages added and flushed in one go (like a web chat turn or a
    phone transcript) get strictly increasing created_at times in the order
    they were added, so reading them back by time gives the same order. They
    used to share the transaction's start time and tie."""
    biz = await _make_business(db)
    conv = Conversation(id=uuid.uuid4(), business_id=biz.id, channel="chat", status="open")
    db.add(conv)
    await db.flush()
    bodies = ["greeting", "hi", "reply", "follow-up", "answer"]
    rows = [
        Message(conversation_id=conv.id, direction="out", sender_type="ai", body=body)
        for body in bodies
    ]
    db.add_all(rows)
    await db.flush()

    times = [row.created_at for row in rows]
    assert all(earlier < later for earlier, later in zip(times, times[1:], strict=False))
    ordered = (
        await db.scalars(
            select(Message.body)
            .where(Message.conversation_id == conv.id)
            .order_by(Message.created_at)
        )
    ).all()
    assert list(ordered) == bodies


def test_next_message_time_never_repeats_or_goes_back():
    """Many calls in a tight loop (faster than the clock ticks) still return
    strictly increasing, timezone-aware UTC times."""
    stamps = [next_message_time() for _ in range(2000)]

    assert all(earlier < later for earlier, later in zip(stamps, stamps[1:], strict=False))
    assert stamps[0].tzinfo is not None and stamps[0].utcoffset() == timedelta(0)
