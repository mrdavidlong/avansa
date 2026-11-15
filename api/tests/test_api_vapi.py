"""Endpoint tests for POST /api/v1/vapi/webhook."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.vapi import _transcript_line_time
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
                    {
                        "role": "system",
                        "content": "Use the business timezone when interpreting dates.",
                    },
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
    msg_result = await db.execute(select(Message).where(Message.conversation_id == conv.id))
    messages = msg_result.scalars().all()
    assert len(messages) == 3
    assert messages[0].sender_type == "customer"
    assert messages[1].sender_type == "ai"


# Milliseconds since the epoch for 2026-11-15 09:00:00 UTC, the start of a
# made-up call; each transcript line below is a few seconds later.
_CALL_START_MS = 1_794_733_200_000


@pytest.mark.asyncio
async def test_end_of_call_stamps_each_line_with_when_it_was_spoken(
    client: AsyncClient, seed_business: Business, db: AsyncSession
) -> None:
    """Transcript lines carrying Vapi's `time` (epoch ms) are saved with that
    time, so the transcript reads back in the order it was spoken instead of
    every line sharing the moment the report arrived."""
    lines = [
        ("assistant", "Thanks for calling Mike's HVAC.", 0),
        ("user", "My furnace is making a noise.", 4_000),
        ("assistant", "Sorry to hear that. What's your name?", 9_500),
        ("user", "Pat.", 12_000),
    ]
    payload = _webhook_payload(
        "end-of-call-report",
        {
            "artifact": {
                "messages": [
                    {"role": role, "message": text, "time": _CALL_START_MS + offset}
                    for role, text, offset in lines
                ]
            }
        },
    )

    assert (await client.post("/api/v1/vapi/webhook", json=payload)).status_code == 200

    conv = (
        await db.execute(select(Conversation).where(Conversation.external_thread_id == CALL_ID))
    ).scalar_one()
    saved = (
        await db.scalars(
            select(Message).where(Message.conversation_id == conv.id).order_by(Message.created_at)
        )
    ).all()
    assert [m.body for m in saved] == [text for _, text, _ in lines]
    assert [m.created_at for m in saved] == [
        datetime.fromtimestamp((_CALL_START_MS + offset) / 1000, UTC) for _, _, offset in lines
    ]


@pytest.mark.asyncio
async def test_end_of_call_without_line_times_still_keeps_transcript_order(
    client: AsyncClient, seed_business: Business, db: AsyncSession
) -> None:
    """With no `time` on the lines, they're saved in one go but still get
    increasing times in transcript order, so ordering by time can't tie."""
    texts = ["Hello?", "Hi, how can I help?", "I need AC repair", "Sure, what's your address?"]
    payload = _webhook_payload(
        "end-of-call-report",
        {
            "artifact": {
                "messages": [
                    {"role": "user" if i % 2 == 0 else "assistant", "content": text}
                    for i, text in enumerate(texts)
                ]
            }
        },
    )

    assert (await client.post("/api/v1/vapi/webhook", json=payload)).status_code == 200

    conv = (
        await db.execute(select(Conversation).where(Conversation.external_thread_id == CALL_ID))
    ).scalar_one()
    saved = (
        await db.scalars(
            select(Message).where(Message.conversation_id == conv.id).order_by(Message.created_at)
        )
    ).all()
    assert [m.body for m in saved] == texts
    assert len({m.created_at for m in saved}) == len(texts)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        pytest.param(
            {"time": _CALL_START_MS}, datetime(2026, 11, 15, 9, 0, tzinfo=UTC), id="epoch-ms"
        ),
        pytest.param(
            {"time": float(_CALL_START_MS + 250)},
            datetime(2026, 11, 15, 9, 0, 0, 250000, tzinfo=UTC),
            id="float-ms",
        ),
        pytest.param({}, None, id="missing"),
        pytest.param({"time": None}, None, id="null"),
        pytest.param({"time": "1794733200000"}, None, id="string"),
        pytest.param({"time": 0}, None, id="zero"),
        pytest.param({"time": -5}, None, id="negative"),
        pytest.param({"time": True}, None, id="boolean"),
    ],
)
def test_transcript_line_time(line: dict, expected: datetime | None) -> None:
    """Vapi's `time` (epoch milliseconds) becomes an aware UTC datetime;
    anything that isn't a positive number means "unknown" (None)."""
    assert _transcript_line_time(line) == expected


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


# ── auth (_verify_vapi_signature) ────────────────────────────────────────────
# Pin every path of the webhook auth: dev short-circuit, the two header-match
# shapes Vapi's UI exposes, the legacy HMAC path, and the prod "no auth ⇒
# reject" gate. Today's prod outage came from quietly returning 401 with no
# secret configured; these tests make the contract explicit so a future
# refactor can't silently re-break it.


def _make_payload() -> dict:
    """Minimal payload accepted by the webhook router (unknown msg type → 200)."""
    return {"message": {"type": "hang", "call": {"id": "call_auth_test"}}}


@pytest.mark.asyncio
async def test_webhook_dev_mode_skips_auth(client: AsyncClient, seed_business: Business) -> None:
    """ENV=dev short-circuits signature verification (default test env)."""
    from app.core.config import settings as app_settings

    original = app_settings.env
    app_settings.env = "dev"  # type: ignore[assignment]
    try:
        resp = await client.post("/api/v1/vapi/webhook", json=_make_payload())
    finally:
        app_settings.env = original  # type: ignore[assignment]
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_webhook_prod_rejects_when_no_secret_configured(
    client: AsyncClient, seed_business: Business
) -> None:
    """ENV=prod + VAPI_WEBHOOK_SECRET unset ⇒ every request 401."""
    from app.core.config import settings as app_settings

    orig_env, orig_secret = app_settings.env, app_settings.vapi_webhook_secret
    app_settings.env = "prod"  # type: ignore[assignment]
    app_settings.vapi_webhook_secret = None  # type: ignore[assignment]
    try:
        resp = await client.post("/api/v1/vapi/webhook", json=_make_payload())
    finally:
        app_settings.env = orig_env  # type: ignore[assignment]
        app_settings.vapi_webhook_secret = orig_secret  # type: ignore[assignment]
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_webhook_prod_accepts_x_vapi_secret_header(
    client: AsyncClient, seed_business: Business
) -> None:
    """The header Vapi's HTTP-Headers UI typically sets (e.g. X-Vapi-Secret)."""
    from app.core.config import settings as app_settings

    orig_env, orig_secret = app_settings.env, app_settings.vapi_webhook_secret
    app_settings.env = "prod"  # type: ignore[assignment]
    app_settings.vapi_webhook_secret = "shared-secret-value"  # type: ignore[assignment]
    try:
        resp = await client.post(
            "/api/v1/vapi/webhook",
            json=_make_payload(),
            headers={"X-Vapi-Secret": "shared-secret-value"},
        )
    finally:
        app_settings.env = orig_env  # type: ignore[assignment]
        app_settings.vapi_webhook_secret = orig_secret  # type: ignore[assignment]
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_webhook_prod_accepts_authorization_bearer(
    client: AsyncClient, seed_business: Business
) -> None:
    """Alternative shape: Authorization: Bearer <secret> (more conventional)."""
    from app.core.config import settings as app_settings

    orig_env, orig_secret = app_settings.env, app_settings.vapi_webhook_secret
    app_settings.env = "prod"  # type: ignore[assignment]
    app_settings.vapi_webhook_secret = "shared-secret-value"  # type: ignore[assignment]
    try:
        resp = await client.post(
            "/api/v1/vapi/webhook",
            json=_make_payload(),
            headers={"Authorization": "Bearer shared-secret-value"},
        )
    finally:
        app_settings.env = orig_env  # type: ignore[assignment]
        app_settings.vapi_webhook_secret = orig_secret  # type: ignore[assignment]
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_webhook_prod_rejects_wrong_secret(
    client: AsyncClient, seed_business: Business
) -> None:
    """A header is present but with the wrong value ⇒ 401, not 200."""
    from app.core.config import settings as app_settings

    orig_env, orig_secret = app_settings.env, app_settings.vapi_webhook_secret
    app_settings.env = "prod"  # type: ignore[assignment]
    app_settings.vapi_webhook_secret = "shared-secret-value"  # type: ignore[assignment]
    try:
        resp = await client.post(
            "/api/v1/vapi/webhook",
            json=_make_payload(),
            headers={"X-Vapi-Secret": "WRONG"},
        )
    finally:
        app_settings.env = orig_env  # type: ignore[assignment]
        app_settings.vapi_webhook_secret = orig_secret  # type: ignore[assignment]
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_webhook_prod_accepts_legacy_hmac_signature(
    client: AsyncClient, seed_business: Business
) -> None:
    """X-Vapi-Signature HMAC path still works for assistants deployed with server.secret."""
    import hashlib
    import hmac as hmac_mod

    from app.core.config import settings as app_settings

    orig_env, orig_secret = app_settings.env, app_settings.vapi_webhook_secret
    app_settings.env = "prod"  # type: ignore[assignment]
    app_settings.vapi_webhook_secret = "shared-secret-value"  # type: ignore[assignment]

    payload = _make_payload()
    body = json.dumps(payload).encode()
    expected = hmac_mod.new(b"shared-secret-value", body, hashlib.sha256).hexdigest()

    try:
        resp = await client.post(
            "/api/v1/vapi/webhook",
            content=body,
            headers={
                "X-Vapi-Signature": f"sha256={expected}",
                "Content-Type": "application/json",
            },
        )
    finally:
        app_settings.env = orig_env  # type: ignore[assignment]
        app_settings.vapi_webhook_secret = orig_secret  # type: ignore[assignment]
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_end_of_call_scores_sentiment_without_a_lead(
    client: AsyncClient, seed_business: Business, db: AsyncSession, monkeypatch
) -> None:
    """Sentiment is scored eagerly at end-of-call, even for a call with no lead.

    Regression guard for the eager-scoring call site living OUTSIDE the
    `if conv.lead_id:` block: an out-of-scope call that never created a lead
    still has a customer who felt something, and that conversation must not be
    silently skipped just because summarization (which is per-lead) is.
    """
    from app.agents import sentiment as sentiment_mod
    from app.agents.sentiment import ConversationSentiment

    async def _fake_score(_db, _conversation_id):
        return ConversationSentiment(
            sentiment="negative", score=15, reason="Told we don't service their area."
        )

    monkeypatch.setattr(sentiment_mod, "score_conversation_sentiment", _fake_score)

    payload = _webhook_payload(
        "end-of-call-report",
        {
            "artifact": {
                "messages": [
                    {"role": "user", "content": "Do you service Portland?"},
                    {"role": "assistant", "content": "Sorry, we only cover the Seattle area."},
                ]
            }
        },
    )
    resp = await client.post("/api/v1/vapi/webhook", json=payload)
    assert resp.status_code == 200

    conv_result = await db.execute(
        select(Conversation).where(Conversation.external_thread_id == CALL_ID)
    )
    conv = conv_result.scalar_one_or_none()
    assert conv is not None
    assert conv.lead_id is None  # the case under test: no lead was ever created
    assert conv.sentiment is not None
    assert conv.sentiment["label"] == "negative"
    assert conv.sentiment["score"] == 15


@pytest.mark.asyncio
async def test_end_of_call_survives_sentiment_failure(
    client: AsyncClient, seed_business: Business, db: AsyncSession, monkeypatch
) -> None:
    """A scoring failure must never break the end-of-call webhook.

    Vapi retries a non-2xx webhook response, and a retried end-of-call-report
    would re-persist the transcript. ensure_conversation_sentiment already
    swallows its own errors; this proves that guarantee holds through the full
    webhook, not just in isolation.
    """
    from app.agents import sentiment as sentiment_mod

    async def _boom(_db, _conversation_id):
        raise RuntimeError("provider exploded")

    monkeypatch.setattr(sentiment_mod, "score_conversation_sentiment", _boom)

    payload = _webhook_payload(
        "end-of-call-report",
        {"artifact": {"messages": [{"role": "user", "content": "hello"}]}},
    )
    resp = await client.post("/api/v1/vapi/webhook", json=payload)

    assert resp.status_code == 200
    conv_result = await db.execute(
        select(Conversation).where(Conversation.external_thread_id == CALL_ID)
    )
    conv = conv_result.scalar_one_or_none()
    assert conv is not None
    assert conv.sentiment is None
