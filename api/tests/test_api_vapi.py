"""Endpoint tests for POST /api/v1/vapi/webhook."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.main import app
from app.models import Agent, Business, Conversation, Message

BUSINESS_ID = str(uuid.uuid4())
CALL_ID = "call_test_abc123"


@pytest_asyncio.fixture
async def seed_business(db: AsyncSession) -> Business:
    biz = Business(
        id=uuid.UUID(BUSINESS_ID),
        name="Test Biz",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
        settings_json={"address": "Seattle, WA"},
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


def _webhook_payload(msg_type: str, extra: dict | None = None) -> dict:
    """Build a minimal Vapi server message payload."""
    base = {
        "message": {
            "type": msg_type,
            "call": {
                "id": CALL_ID,
                "metadata": {"business_id": BUSINESS_ID},
            },
            **(extra or {}),
        }
    }
    return base


@pytest.mark.asyncio
async def test_status_update_returns_ok(client: AsyncClient, seed_business: Business) -> None:
    payload = _webhook_payload("status-update", {"status": "in-progress"})
    resp = await client.post("/api/v1/vapi/webhook", json=payload)
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


@pytest.mark.asyncio
async def test_hang_event_returns_ok(client: AsyncClient, seed_business: Business) -> None:
    payload = _webhook_payload("hang")
    resp = await client.post("/api/v1/vapi/webhook", json=payload)
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_end_of_call_persists_transcript(
    client: AsyncClient, seed_business: Business, db: AsyncSession
) -> None:
    """end-of-call-report creates a Conversation and persists Message rows."""
    payload = _webhook_payload(
        "end-of-call-report",
        {
            "artifact": {
                "messages": [
                    {"role": "system", "content": "Use the business timezone when interpreting dates."},
                    {"role": "user", "content": "I need AC repair"},
                    {"role": "assistant", "content": "I can help with that. What's your address?"},
                    {"role": "user", "content": "123 Main St, Bellevue"},
                ]
            }
        },
    )
    resp = await client.post("/api/v1/vapi/webhook", json=payload)
    assert resp.status_code == 200

    # Verify conversation was created with the call ID as external_thread_id.
    conv_result = await db.execute(
        select(Conversation).where(Conversation.external_thread_id == CALL_ID)
    )
    conv = conv_result.scalar_one_or_none()
    assert conv is not None
    assert conv.channel == "phone"
    assert conv.status == "closed"
    assert conv.system_prompt == "Use the business timezone when interpreting dates."

    # Verify 3 message rows were persisted.
    msg_result = await db.execute(
        select(Message).where(Message.conversation_id == conv.id)
    )
    messages = msg_result.scalars().all()
    assert len(messages) == 3
    assert messages[0].sender_type == "customer"
    assert messages[1].sender_type == "ai"


@pytest.mark.asyncio
async def test_end_of_call_second_call_reuses_conversation(
    client: AsyncClient, seed_business: Business, db: AsyncSession
) -> None:
    """A second end-of-call for the same call ID reuses the existing Conversation."""
    payload = _webhook_payload(
        "end-of-call-report",
        {"artifact": {"messages": [{"role": "user", "content": "hello"}]}},
    )
    await client.post("/api/v1/vapi/webhook", json=payload)
    await client.post("/api/v1/vapi/webhook", json=payload)

    result = await db.execute(
        select(Conversation).where(Conversation.external_thread_id == CALL_ID)
    )
    convs = result.scalars().all()
    assert len(convs) == 1  # only one conversation, not two


@pytest.mark.asyncio
async def test_invalid_json_returns_400(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/vapi/webhook",
        content=b"not json",
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_missing_business_id_in_assistant_request(
    client: AsyncClient, seed_business: Business
) -> None:
    """assistant-request without business_id in metadata returns 400."""
    payload = {
        "message": {
            "type": "assistant-request",
            "call": {"id": CALL_ID, "metadata": {}},  # no business_id
        }
    }
    resp = await client.post("/api/v1/vapi/webhook", json=payload)
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_tool_calls_skipped_when_concierge_disabled(
    client: AsyncClient, seed_business: Business, db: AsyncSession
) -> None:
    db.add(
        Agent(
            business_id=uuid.UUID(BUSINESS_ID),
            type="concierge",
            voice_agent_enabled=False,
            use_knowledge=True,
            tone="friendly_concise",
        )
    )
    await db.flush()

    payload = _webhook_payload(
        "tool-calls",
        {
            "toolCallList": [
                {
                    "id": "tool_1",
                    "function": {
                        "name": "get_availability",
                        "arguments": json.dumps(
                            {
                                "service_type": "AC Repair",
                                "date_preference": "tomorrow",
                            }
                        ),
                    },
                }
            ]
        },
    )

    resp = await client.post("/api/v1/vapi/webhook", json=payload)

    assert resp.status_code == 200
    result = resp.json()["results"][0]
    assert result["toolCallId"] == "tool_1"
    assert "currently paused" in result["result"]
