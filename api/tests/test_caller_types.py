"""Caller types (Contacts M2): classifying conversations and hiding non-contacts.

Covers the classifier's store/skip rules (LLM stubbed), the end-of-call hook,
the web-chat quiet-period job, which contacts the list hides, and the
"this is a real contact" restore. The real prompt's judgment is checked
separately by `test_caller_type_live.py` (marked live_llm, not run by default).
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents import caller_type as caller_type_mod
from app.agents.caller_type import CallerTypeRead, ensure_conversation_caller_type
from app.core.auth import AuthUser, get_current_user
from app.core.database import get_db
from app.main import app
from app.models import Business, Conversation, Customer, Lead, Message, ScheduledTask
from app.services import caller_type_jobs, scheduler
from app.services.caller_type_jobs import (
    CALLER_TYPE_KIND,
    QUIET_PERIOD,
    classify_quiet_chat,
    schedule_chat_caller_type,
)
from app.services.scheduler import DueTask

pytestmark = pytest.mark.asyncio

BUSINESS_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")  # the dev user's business


@pytest_asyncio.fixture
async def business(db: AsyncSession) -> Business:
    biz = Business(
        id=BUSINESS_ID,
        name="Mike's HVAC",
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
        app.dependency_overrides.pop(get_current_user, None)


@pytest.fixture
def classifier(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    """Stub the classifier. Set state["result"] to what it returns (None = nothing to store)."""
    state: dict[str, object] = {
        "result": CallerTypeRead(caller_type="spam", reason="Recorded warranty pitch."),
        "calls": 0,
    }

    async def _fake(_db: AsyncSession, _conversation_id: uuid.UUID) -> CallerTypeRead | None:
        state["calls"] = int(state["calls"]) + 1  # type: ignore[arg-type]
        return state["result"]  # type: ignore[return-value]

    monkeypatch.setattr(caller_type_mod, "classify_caller_type", _fake)
    return state


async def _contact(db: AsyncSession, name: str, phone: str) -> Customer:
    customer = Customer(business_id=BUSINESS_ID, name=name, phone=phone)
    db.add(customer)
    await db.flush()
    return customer


async def _conversation(
    db: AsyncSession, customer: Customer | None, caller_type: str | None, channel: str = "phone"
) -> Conversation:
    conv = Conversation(
        business_id=BUSINESS_ID,
        customer_id=customer.id if customer else None,
        channel=channel,
        status="closed",
        caller_type=caller_type,
    )
    db.add(conv)
    await db.flush()
    return conv


# ── Storing a classification ─────────────────────────────────────


async def test_classification_is_stored_with_its_reason(
    db: AsyncSession, business: Business, classifier: dict[str, object]
) -> None:
    """A classified conversation gets the caller type and the one-line reason."""
    conv = await _conversation(db, None, None)
    assert await ensure_conversation_caller_type(db, conv) == "spam"
    assert (conv.caller_type, conv.caller_type_reason) == ("spam", "Recorded warranty pitch.")


async def test_nothing_to_classify_leaves_it_unclassified(
    db: AsyncSession, business: Business, classifier: dict[str, object]
) -> None:
    """When the classifier has nothing (no customer speech, or the LLM failed), the
    conversation stays unclassified, which the page treats as a real contact."""
    classifier["result"] = None
    conv = await _conversation(db, None, None)
    assert await ensure_conversation_caller_type(db, conv) is None
    assert conv.caller_type is None


async def test_greeting_only_conversation_is_not_sent_to_the_llm(
    db: AsyncSession, business: Business, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A chat where only the AI's greeting exists never reaches the model (it would guess)."""

    def _no_llm(**_kwargs: object) -> None:
        raise AssertionError("the LLM must not be called for a greeting-only thread")

    monkeypatch.setattr(caller_type_mod, "_build_llm", _no_llm)
    conv = await _conversation(db, None, None, channel="chat")
    db.add(
        Message(
            conversation_id=conv.id, direction="out", sender_type="ai", body="Hi! How can I help?"
        )
    )
    await db.flush()
    assert await caller_type_mod.classify_caller_type(db, conv.id) is None


async def test_end_of_call_classifies_the_call(
    client: AsyncClient, db: AsyncSession, business: Business, classifier: dict[str, object]
) -> None:
    """Vapi's end-of-call report classifies the call along with saving its transcript."""
    payload = {
        "message": {
            "type": "end-of-call-report",
            "call": {
                "id": "call_spam_1",
                "metadata": {"business_id": str(BUSINESS_ID)},
                "customer": {"number": "+14255550123"},
            },
            "artifact": {
                "messages": [
                    {
                        "role": "user",
                        "content": "This is your final notice about your car's warranty.",
                    }
                ]
            },
        }
    }
    assert (await client.post("/api/v1/vapi/webhook", json=payload)).status_code == 200
    conv = (
        await db.execute(
            select(Conversation).where(Conversation.external_thread_id == "call_spam_1")
        )
    ).scalar_one()
    assert conv.caller_type == "spam"


# ── Which contacts are hidden ────────────────────────────────────


@pytest.mark.parametrize(
    ("caller_types", "has_lead", "confirmed_real", "hidden"),
    [
        pytest.param(["spam"], False, False, True, id="only-spam-is-hidden"),
        pytest.param(
            ["vendor", "wrong_number"], False, False, True, id="all-non-contact-types-hidden"
        ),
        pytest.param(["job_seeker"], False, False, True, id="job-seeker-hidden"),
        pytest.param(
            ["spam", "prospect"], False, False, False, id="one-real-conversation-keeps-them"
        ),
        pytest.param(
            ["spam", None], False, False, False, id="unclassified-conversation-keeps-them"
        ),
        pytest.param(["unsure"], False, False, False, id="unsure-stays-visible"),
        pytest.param(["vendor"], True, False, False, id="any-lead-keeps-them"),
        pytest.param(["spam"], False, True, False, id="confirmed-real-keeps-them"),
        pytest.param([], False, False, False, id="no-conversations-stays-visible"),
    ],
)
async def test_who_is_hidden(
    client: AsyncClient,
    db: AsyncSession,
    business: Business,
    caller_types: list[str | None],
    has_lead: bool,
    confirmed_real: bool,
    hidden: bool,
) -> None:
    """Table: a contact's conversation caller types, whether they have a lead or were
    confirmed real, and whether the list hides them. Hidden only when every
    conversation is spam / vendor / wrong number / job seeker, with no lead and no
    "this is a real contact"."""
    customer = await _contact(db, "Caller", "+14255550150")
    if confirmed_real:
        customer.confirmed_real_at = datetime.now(UTC)
    for caller_type in caller_types:
        await _conversation(db, customer, caller_type)
    if has_lead:
        db.add(Lead(business_id=BUSINESS_ID, customer_id=customer.id, stage="new"))
    await db.flush()

    visible = (await client.get("/api/v1/contacts")).json()
    filtered = (await client.get("/api/v1/contacts", params={"filtered": "true"})).json()
    assert [row["id"] for row in visible["contacts"]] == ([] if hidden else [str(customer.id)])
    assert [row["id"] for row in filtered["contacts"]] == ([str(customer.id)] if hidden else [])
    assert visible["filtered_count"] == (1 if hidden else 0)


async def test_hidden_contacts_are_left_out_of_the_chip_counts(
    client: AsyncClient, db: AsyncSession, business: Business
) -> None:
    """A robocaller doesn't inflate All or Contacted; it only counts toward Filtered."""
    robocaller = await _contact(db, "", "+14255550151")
    await _conversation(db, robocaller, "spam")
    asker = await _contact(db, "Ana Lopez", "+14255550152")
    await _conversation(db, asker, "prospect")

    body = (await client.get("/api/v1/contacts")).json()
    assert body["all_count"] == 1
    assert body["stage_counts"]["contacted"] == 1
    assert body["filtered_count"] == 1


async def test_saying_they_are_a_past_customer_gives_the_badge(
    client: AsyncClient, db: AsyncSession, business: Business
) -> None:
    """A caller classified existing_customer ("you were out here last year") gets the
    Customer badge even with no completed booking in Avansa."""
    customer = await _contact(db, "Returning", "+14255550153")
    await _conversation(db, customer, "existing_customer")
    row = (await client.get("/api/v1/contacts")).json()["contacts"][0]
    assert row["is_customer"] is True


async def test_detail_shows_each_conversations_caller_type(
    client: AsyncClient, db: AsyncSession, business: Business
) -> None:
    """The contact page shows why a conversation was classified the way it was."""
    customer = await _contact(db, "Pitch", "+14255550154")
    conv = await _conversation(db, customer, "vendor")
    conv.caller_type_reason = "Offered SEO services."
    await db.flush()
    body = (await client.get(f"/api/v1/contacts/{customer.id}")).json()
    assert body["is_filtered"] is True
    assert body["conversations"][0]["caller_type"] == "vendor"
    assert body["conversations"][0]["caller_type_reason"] == "Offered SEO services."


# ── "This is a real contact" ─────────────────────────────────────


async def test_confirm_real_unhides_the_contact(
    client: AsyncClient, db: AsyncSession, business: Business
) -> None:
    """A team member restores a contact the filter hid; they show in the list again,
    and confirming twice is harmless."""
    customer = await _contact(db, "Misjudged", "+14255550155")
    await _conversation(db, customer, "wrong_number")

    for _ in range(2):
        resp = await client.post(f"/api/v1/contacts/{customer.id}/confirm-real")
        assert resp.status_code == 200
        assert resp.json()["is_filtered"] is False
    assert [row["id"] for row in (await client.get("/api/v1/contacts")).json()["contacts"]] == [
        str(customer.id)
    ]


async def test_confirm_real_is_tenant_scoped(
    client: AsyncClient, db: AsyncSession, business: Business
) -> None:
    """Another business's user gets 404 restoring my contact, and nothing changes."""
    customer = await _contact(db, "Mine", "+14255550156")
    other = AuthUser(id=uuid.uuid4(), email="x@example.com", business_id=uuid.uuid4(), role="owner")
    app.dependency_overrides[get_current_user] = lambda: other
    assert (await client.post(f"/api/v1/contacts/{customer.id}/confirm-real")).status_code == 404
    await db.refresh(customer)
    assert customer.confirmed_real_at is None


# ── Web chats: classify after a quiet period ─────────────────────


@pytest.fixture
def job_db(engine, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: ANN001
    """The job opens its own sessions; point them at the test database."""
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(caller_type_jobs, "AsyncSessionLocal", factory)
    monkeypatch.setattr(scheduler, "AsyncSessionLocal", factory)


async def _pending_tasks(db: AsyncSession) -> list[ScheduledTask]:
    return list(
        (
            await db.execute(
                select(ScheduledTask).where(
                    ScheduledTask.kind == CALLER_TYPE_KIND, ScheduledTask.status == "pending"
                )
            )
        ).scalars()
    )


async def test_each_chat_gets_one_pending_task(db: AsyncSession, business: Business) -> None:
    """Several customer messages in one chat book a single task, 30 minutes out."""
    conv = await _conversation(db, None, None, channel="chat")
    now = datetime(2026, 11, 16, 12, 0, tzinfo=UTC)
    await schedule_chat_caller_type(db, conv, now=now)
    await schedule_chat_caller_type(db, conv, now=now + timedelta(minutes=5))
    tasks = await _pending_tasks(db)
    assert len(tasks) == 1
    assert tasks[0].payload == {"conversation_id": str(conv.id)}
    assert tasks[0].run_at.replace(tzinfo=UTC) == now + QUIET_PERIOD


async def test_job_waits_while_the_chat_is_still_active(
    db: AsyncSession, business: Business, classifier: dict[str, object], job_db: None
) -> None:
    """The visitor wrote 5 minutes ago: the job doesn't classify, it moves itself to
    30 minutes after that message."""
    conv = await _conversation(db, None, None, channel="chat")
    db.add(
        Message(
            conversation_id=conv.id,
            direction="in",
            sender_type="customer",
            body="still there?",
            created_at=datetime.now(UTC) - timedelta(minutes=5),
        )
    )
    await db.commit()

    outcome = await classify_quiet_chat(
        DueTask(
            id=uuid.uuid4(),
            business_id=BUSINESS_ID,
            run_at=datetime.now(UTC),
            payload={"conversation_id": str(conv.id)},
        )
    )
    assert outcome.status == "skipped"
    assert classifier["calls"] == 0
    assert len(await _pending_tasks(db)) == 1


async def test_job_classifies_a_quiet_chat(
    db: AsyncSession, business: Business, classifier: dict[str, object], job_db: None
) -> None:
    """Quiet for over 30 minutes: the chat is classified and stored."""
    conv = await _conversation(db, None, None, channel="chat")
    db.add(
        Message(
            conversation_id=conv.id,
            direction="in",
            sender_type="customer",
            body="are you hiring?",
            created_at=datetime.now(UTC) - timedelta(hours=1),
        )
    )
    await db.commit()

    outcome = await classify_quiet_chat(
        DueTask(
            id=uuid.uuid4(),
            business_id=BUSINESS_ID,
            run_at=datetime.now(UTC),
            payload={"conversation_id": str(conv.id)},
        )
    )
    assert outcome.status == "done"
    await db.refresh(conv)
    assert conv.caller_type == "spam"


async def test_job_skips_a_deleted_chat(
    db: AsyncSession, business: Business, classifier: dict[str, object], job_db: None
) -> None:
    """The contact (and chat) was deleted before the job ran: nothing to do."""
    outcome = await classify_quiet_chat(
        DueTask(
            id=uuid.uuid4(),
            business_id=BUSINESS_ID,
            run_at=datetime.now(UTC),
            payload={"conversation_id": str(uuid.uuid4())},
        )
    )
    assert outcome.status == "skipped"
    assert classifier["calls"] == 0
