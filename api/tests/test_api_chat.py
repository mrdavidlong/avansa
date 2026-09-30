"""Endpoint tests for POST /api/v1/chat/message.

The agent itself (``run_chat_turn``) is stubbed where ``chat.py`` imports it:
these tests cover routing, tenant lookup, conversation continuity and message
persistence — not model output, which belongs to the eval harness
(docs/EVALS.md). One key-gated ``live_llm`` smoke test exercises the real agent
and is excluded from default runs.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1 import chat as chat_module
from app.core.database import get_db
from app.main import app
from app.models import Agent, Business, Message

BUSINESS_ID = "22222222-2222-2222-2222-222222222222"
STUB_REPLY = "Stubbed agent reply."


@dataclass
class RecordedTurn:
    """One call the stubbed agent received from the chat endpoint."""

    user_message: str
    conversation_id: str
    # Bodies of the prior Message rows passed in as history, oldest first.
    prior_bodies: list[str] = field(default_factory=list)


@pytest.fixture(autouse=True)
def stub_agent(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> list[RecordedTurn]:
    """Replace run_chat_turn in the endpoint module with a canned reply.

    Returns the list of turns the stub received so tests can assert what the
    endpoint handed the agent. Skipped for ``live_llm`` tests, which need the
    real agent.
    """
    recorded: list[RecordedTurn] = []
    if request.node.get_closest_marker("live_llm") is not None:
        return recorded

    async def _fake_run_chat_turn(
        *,
        business_id: str,
        conversation_id: str,
        user_message: str,
        prior_messages: list[Message],
        db: AsyncSession,
    ) -> str:
        recorded.append(
            RecordedTurn(
                user_message=user_message,
                conversation_id=conversation_id,
                prior_bodies=[m.body for m in prior_messages],
            )
        )
        return STUB_REPLY

    monkeypatch.setattr(chat_module, "run_chat_turn", _fake_run_chat_turn)
    return recorded


@pytest_asyncio.fixture
async def seed_business(db: AsyncSession) -> Business:
    biz = Business(
        id=uuid.UUID(BUSINESS_ID),
        name="Mike's HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
    )
    db.add(biz)
    db.add(
        Agent(
            business_id=uuid.UUID(BUSINESS_ID),
            type="concierge",
            opening_message=(
                "Hello, welcome to Mike's HVAC. What can we do for you today? "
                "Just let us know"
            ),
            tone="friendly_concise",
            use_knowledge=True,
            voice_agent_enabled=False,
        )
    )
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


pytestmark = pytest.mark.asyncio


async def test_chat_first_turn(client: AsyncClient, seed_business: Business) -> None:
    resp = await client.post(
        "/api/v1/chat/message",
        json={"business_id": BUSINESS_ID, "message": "hello"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert "reply" in data
    assert "conversation_id" in data
    assert len(data["conversation_id"]) > 0


async def test_chat_continues_conversation(client: AsyncClient, seed_business: Business) -> None:
    first = await client.post(
        "/api/v1/chat/message",
        json={"business_id": BUSINESS_ID, "message": "hello"},
    )
    conv_id = first.json()["conversation_id"]

    second = await client.post(
        "/api/v1/chat/message",
        json={"business_id": BUSINESS_ID, "message": "I need AC repair", "conversation_id": conv_id},
    )
    assert second.status_code == 200
    assert second.json()["conversation_id"] == conv_id


async def test_chat_unknown_business(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/chat/message",
        json={"business_id": str(uuid.uuid4()), "message": "hello"},
    )
    assert resp.status_code == 404


async def test_chat_invalid_business_id(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/chat/message",
        json={"business_id": "not-a-uuid", "message": "hello"},
    )
    assert resp.status_code == 422


async def test_chat_first_turn_persists_opening_greeting(
    client: AsyncClient, seed_business: Business, db: AsyncSession
) -> None:
    """A new conversation should start with the AI greeting the widget showed."""
    resp = await client.post(
        "/api/v1/chat/message",
        json={"business_id": BUSINESS_ID, "message": "furnace repair"},
    )
    conv_id = resp.json()["conversation_id"]

    result = await db.execute(
        select(Message)
        .where(Message.conversation_id == uuid.UUID(conv_id))
        .order_by(Message.created_at)
    )
    messages = result.scalars().all()

    # First message is the persisted AI greeting, then the customer's message.
    assert messages[0].sender_type == "ai"
    assert messages[0].direction == "out"
    assert messages[0].body == (
        "Hello, welcome to Mike's HVAC. What can we do for you today? "
        "Just let us know"
    )
    assert messages[1].sender_type == "customer"
    assert messages[1].body == "furnace repair"


async def test_chat_config_uses_agent_opening_message(
    client: AsyncClient, seed_business: Business
) -> None:
    resp = await client.get(f"/api/v1/chat/config?business_id={BUSINESS_ID}")

    assert resp.status_code == 200
    assert resp.json()["opening_message"] == (
        "Hello, welcome to Mike's HVAC. What can we do for you today? "
        "Just let us know"
    )


async def test_stubbed_turns_persist_messages_in_order(
    client: AsyncClient,
    seed_business: Business,
    db: AsyncSession,
    stub_agent: list[RecordedTurn],
) -> None:
    """Two turns persist greeting → customer → AI → customer → AI, and the
    agent sees the prior history (without the in-flight message) each turn."""
    first = await client.post(
        "/api/v1/chat/message",
        json={"business_id": BUSINESS_ID, "message": "my AC is broken"},
    )
    conv_id = first.json()["conversation_id"]
    assert first.json()["reply"] == STUB_REPLY
    await client.post(
        "/api/v1/chat/message",
        json={"business_id": BUSINESS_ID, "message": "Tuesday works", "conversation_id": conv_id},
    )

    result = await db.execute(
        select(Message)
        .where(Message.conversation_id == uuid.UUID(conv_id))
        .order_by(Message.created_at)
    )
    persisted = [(m.sender_type, m.body) for m in result.scalars().all()]
    greeting = "Hello, welcome to Mike's HVAC. What can we do for you today? Just let us know"
    assert persisted == [
        ("ai", greeting),
        ("customer", "my AC is broken"),
        ("ai", STUB_REPLY),
        ("customer", "Tuesday works"),
        ("ai", STUB_REPLY),
    ]

    assert [turn.user_message for turn in stub_agent] == ["my AC is broken", "Tuesday works"]
    assert stub_agent[0].prior_bodies == [greeting]
    assert stub_agent[1].prior_bodies == [greeting, "my AC is broken", STUB_REPLY]


@pytest.mark.live_llm
@pytest.mark.skipif(
    not os.getenv("OPENAI_API_KEY") and not os.getenv("ANTHROPIC_API_KEY"),
    reason="live smoke test needs an LLM API key",
)
async def test_live_chat_turn_smoke(client: AsyncClient, seed_business: Business) -> None:
    """Real agent, real model: the endpoint returns a non-empty reply.

    Billable — excluded from default runs; run with ``pytest -m live_llm``.
    """
    resp = await client.post(
        "/api/v1/chat/message",
        json={"business_id": BUSINESS_ID, "message": "hello"},
    )
    assert resp.status_code == 200
    assert resp.json()["reply"].strip()
