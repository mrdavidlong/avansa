"""Customer email (Contacts M5): addresses, unsubscribe links and list, sending,
webhooks, received replies reaching the AI, and the owner's draft approval.

Resend and the LLM are stubbed throughout; nothing leaves the test.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.auth import AuthUser, get_current_user
from app.core.config import settings
from app.core.database import get_db
from app.main import app
from app.models import Business, Conversation, Customer, EmailUnsubscribe, Message
from app.services import customer_email, email_inbound
from app.services.customer_email import (
    ReceivedEmail,
    UnsubscribeLinkError,
    ensure_reply_token,
    read_unsubscribe_token,
    record_unsubscribe,
    reply_token_from_recipients,
    send_customer_email,
    strip_quoted_reply,
    unsubscribe_token,
    webhook_signature_valid,
)
from app.services.email_inbound import EMAIL_APPROVAL_KEY, handle_received_email, is_stop_request

pytestmark = pytest.mark.asyncio

BUSINESS_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")  # the dev user's business
DOMAIN = "mail.business.example"
WEBHOOK_SECRET = "whsec_" + base64.b64encode(b"test-webhook-key-1234567890").decode()


@pytest.fixture(autouse=True)
def email_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    """Customer email is set up, with test values (no request ever leaves; see `resend`)."""
    monkeypatch.setattr(settings, "customer_email_domain", DOMAIN)
    monkeypatch.setattr(settings, "resend_api_key", "re_test")
    monkeypatch.setattr(settings, "email_link_secret", "link-secret-for-tests")
    monkeypatch.setattr(settings, "webhook_url", "https://api.example.test")
    monkeypatch.setattr(settings, "resend_inbound_webhook_secret", WEBHOOK_SECRET)
    monkeypatch.setattr(settings, "resend_events_webhook_secret", WEBHOOK_SECRET)


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict[str, Any]) -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = json.dumps(payload)

    def json(self) -> dict[str, Any]:
        return self._payload


@pytest.fixture
def resend(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Stub Resend's send call. `state["sent"]` lists each payload; set state["status"] to fail."""
    state: dict[str, Any] = {"sent": [], "status": 200}

    class _Client:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _Client:
            return self

        async def __aexit__(self, *_args: Any) -> None:
            return None

        async def post(
            self, _url: str, json: dict[str, Any], headers: dict[str, str]
        ) -> _FakeResponse:  # noqa: A002
            state["sent"].append(json)
            return _FakeResponse(state["status"], {"id": f"re_{len(state['sent'])}"})

    monkeypatch.setattr(customer_email.httpx, "AsyncClient", _Client)
    return state


@pytest_asyncio.fixture
async def business(db: AsyncSession) -> Business:
    biz = Business(
        id=BUSINESS_ID,
        name="Mike's HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
        settings_json={},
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


# ── Addresses and links ──────────────────────────────────────────


async def test_reply_token_is_random_stable_and_routes_back(business: Business) -> None:
    """A business gets one random reply token; reply+<token>@domain finds it, other addresses don't."""
    token = ensure_reply_token(business)
    assert ensure_reply_token(business) == token
    assert reply_token_from_recipients(("someone@else.com", f"reply+{token}@{DOMAIN}")) == token
    assert reply_token_from_recipients((f"reply+{token}@other-domain.com",)) is None
    assert reply_token_from_recipients((f"messages@{DOMAIN}",)) is None


async def test_unsubscribe_token_round_trip_and_tampering() -> None:
    """A link names one address at one business; changing the address breaks it."""
    token = unsubscribe_token(BUSINESS_ID, "Ana@Example.com")
    assert read_unsubscribe_token(token) == (BUSINESS_ID, "ana@example.com")
    payload, signature = token.split(".")
    forged = (
        base64.urlsafe_b64encode(f"{BUSINESS_ID}:boss@example.com".encode()).decode().rstrip("=")
    )
    with pytest.raises(UnsubscribeLinkError):
        read_unsubscribe_token(f"{forged}.{signature}")
    with pytest.raises(UnsubscribeLinkError):
        read_unsubscribe_token("garbage")


def _signed_headers(
    body: bytes, secret: str = WEBHOOK_SECRET, at: int | None = None
) -> dict[str, str]:
    timestamp = str(at if at is not None else int(time.time()))
    key = base64.b64decode(secret.removeprefix("whsec_"))
    signature = base64.b64encode(
        hmac.new(key, f"msg_1.{timestamp}.".encode() + body, hashlib.sha256).digest()
    ).decode()
    return {"svix-id": "msg_1", "svix-timestamp": timestamp, "svix-signature": f"v1,{signature}"}


@pytest.mark.parametrize(
    ("headers_for", "valid"),
    [
        pytest.param(lambda body: _signed_headers(body), True, id="signed-now"),
        pytest.param(
            lambda body: _signed_headers(body, at=int(time.time()) - 3600), False, id="an-hour-old"
        ),
        pytest.param(
            lambda body: _signed_headers(
                body, secret="whsec_" + base64.b64encode(b"other").decode()
            ),
            False,
            id="other-secret",
        ),
        pytest.param(lambda body: {}, False, id="unsigned"),
    ],
)
async def test_webhook_signature(headers_for: Any, valid: bool) -> None:
    """Table: a webhook's signature headers and whether it's accepted as Resend's."""
    body = b'{"type":"email.received"}'
    assert webhook_signature_valid(body, headers_for(body), WEBHOOK_SECRET) is valid


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param(
            "Sounds good, Tuesday works.\n\nOn Mon, Nov 16, 2026 Mike's HVAC wrote:\n> Hi Ana",
            "Sounds good, Tuesday works.",
            id="gmail-quote",
        ),
        pytest.param(
            "Yes please\n-----Original Message-----\nFrom: Mike's HVAC",
            "Yes please",
            id="outlook-quote",
        ),
        pytest.param("Yes\n> earlier line\nthanks", "Yes\nthanks", id="inline-quote-lines"),
    ],
)
async def test_strip_quoted_reply(text: str, expected: str) -> None:
    """Table: a reply as mail apps send it, and the new part the AI reads."""
    assert strip_quoted_reply(text) == expected


@pytest.mark.parametrize(
    ("text", "stop"),
    [
        pytest.param("Please stop emailing me", True, id="stop-emailing"),
        pytest.param("unsubscribe", True, id="unsubscribe"),
        pytest.param("Remove me from your list", True, id="remove-me"),
        pytest.param("Don't email me again", True, id="dont-email"),
        pytest.param(
            "Can you stop by Tuesday to look at the furnace?", False, id="stop-by-is-not-stop"
        ),
        pytest.param("Yes, book me in", False, id="booking"),
    ],
)
async def test_stop_requests(text: str, stop: bool) -> None:
    """Table: reply text and whether it asks us to stop emailing."""
    assert is_stop_request(text) is stop


# ── Sending ──────────────────────────────────────────────────────


async def test_campaign_email_has_one_click_unsubscribe(
    db: AsyncSession, business: Business, resend: dict[str, Any]
) -> None:
    """A campaign email goes from the business's name on the customer domain, replies
    route back to it, and it carries the List-Unsubscribe headers Gmail requires."""
    campaign_id = uuid.uuid4()
    result = await send_customer_email(
        db, business, "Ana@Example.com", "Tune-up time", "Hi Ana", campaign_id=campaign_id
    )
    assert result.status == "sent"
    sent = resend["sent"][0]
    assert sent["from"] == f"Mike's HVAC <messages@{DOMAIN}>"
    assert sent["reply_to"] == f"reply+{business.settings_json['email_reply_token']}@{DOMAIN}"
    assert sent["to"] == ["ana@example.com"]
    assert sent["headers"]["List-Unsubscribe"].startswith(
        "<https://api.example.test/api/v1/email/unsubscribe?token="
    )
    assert sent["headers"]["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert {"name": "campaign_id", "value": str(campaign_id)} in sent["tags"]


async def test_unsubscribed_address_gets_no_campaign_but_does_get_replies(
    db: AsyncSession, business: Business, resend: dict[str, Any]
) -> None:
    """Someone on the unsubscribe list gets no campaign email, but if they write to us
    themselves, the answer still goes out (threaded with In-Reply-To)."""
    await record_unsubscribe(db, business.id, "ana@example.com", "link")
    blocked = await send_customer_email(
        db, business, "ana@example.com", "Offer", "x", campaign_id=uuid.uuid4()
    )
    assert blocked.status == "unsubscribed"
    answer = await send_customer_email(
        db, business, "ana@example.com", "Re: Question", "Hi", in_reply_to="<abc@mail>"
    )
    assert answer.status == "sent"
    assert len(resend["sent"]) == 1
    assert resend["sent"][0]["headers"]["In-Reply-To"] == "<abc@mail>"


async def test_nothing_sends_until_email_is_set_up(
    db: AsyncSession, business: Business, resend: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no customer email domain configured, sends are skipped, not errors."""
    monkeypatch.setattr(settings, "customer_email_domain", None)
    assert (
        await send_customer_email(db, business, "a@b.com", "s", "t")
    ).status == "skipped_not_configured"
    assert resend["sent"] == []


async def test_resend_refusal_is_reported(
    db: AsyncSession, business: Business, resend: dict[str, Any]
) -> None:
    """A Resend error comes back as status "error", never an exception."""
    resend["status"] = 422
    assert (await send_customer_email(db, business, "a@b.com", "s", "t")).status == "error"


# ── Unsubscribe page ─────────────────────────────────────────────


async def test_unsubscribe_link_asks_first_then_unsubscribes(
    client: AsyncClient, db: AsyncSession, business: Business
) -> None:
    """Opening the link shows a button and records nothing (mail scanners open links);
    pressing it (or a mail app's one-click POST) records the unsubscribe, idempotently."""
    token = unsubscribe_token(business.id, "ana@example.com")
    page = await client.get("/api/v1/email/unsubscribe", params={"token": token})
    assert page.status_code == 200 and "Unsubscribe" in page.text
    assert (await db.execute(select(EmailUnsubscribe))).scalars().all() == []

    for _ in range(2):
        done = await client.post(
            "/api/v1/email/unsubscribe",
            params={"token": token},
            content="List-Unsubscribe=One-Click",
        )
        assert done.status_code == 200
    rows = (await db.execute(select(EmailUnsubscribe))).scalars().all()
    assert [(row.email, row.reason) for row in rows] == [("ana@example.com", "link")]


async def test_bad_unsubscribe_link_is_404(client: AsyncClient, business: Business) -> None:
    """A tampered or garbled link shows "expired" (404), and unsubscribes nobody."""
    assert (
        await client.post("/api/v1/email/unsubscribe", params={"token": "nope.nope"})
    ).status_code == 404


# ── Webhooks ─────────────────────────────────────────────────────


async def test_webhooks_refuse_until_set_up_and_unsigned_posts(
    client: AsyncClient, business: Business, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a secret the webhooks answer 503; with one, an unsigned post is 403."""
    body = b'{"type":"email.bounced","data":{}}'
    assert (await client.post("/api/v1/email/events", content=body)).status_code == 403
    monkeypatch.setattr(settings, "resend_events_webhook_secret", None)
    assert (
        await client.post("/api/v1/email/events", content=body, headers=_signed_headers(body))
    ).status_code == 503


@pytest.mark.parametrize(
    ("event_type", "reason"), [("email.bounced", "bounce"), ("email.complained", "complaint")]
)
async def test_bounce_or_complaint_unsubscribes(
    client: AsyncClient, db: AsyncSession, business: Business, event_type: str, reason: str
) -> None:
    """A bounce or spam complaint on a business's email puts that address on its list."""
    body = json.dumps(
        {
            "type": event_type,
            "data": {"to": ["Ana <ana@example.com>"], "tags": {"business_id": str(business.id)}},
        }
    ).encode()
    resp = await client.post("/api/v1/email/events", content=body, headers=_signed_headers(body))
    assert resp.status_code == 200
    row = (await db.execute(select(EmailUnsubscribe))).scalar_one()
    assert (row.email, row.reason) == ("ana@example.com", reason)


async def test_inbound_webhook_fetches_and_hands_off(
    client: AsyncClient, business: Business, monkeypatch: pytest.MonkeyPatch
) -> None:
    """email.received: the email is fetched while Resend waits, then handled in the background."""
    handled: list[str] = []

    async def _fetch(email_id: str) -> ReceivedEmail:
        return _received(email_id=email_id, token="x" * 16)

    async def _handle(email: ReceivedEmail) -> str:
        handled.append(email.id)
        return "drafted"

    monkeypatch.setattr("app.api.v1.email.fetch_received_email", _fetch)
    monkeypatch.setattr("app.api.v1.email.handle_received_email", _handle)
    body = json.dumps({"type": "email.received", "data": {"email_id": "em_1"}}).encode()
    resp = await client.post("/api/v1/email/inbound", content=body, headers=_signed_headers(body))
    assert resp.status_code == 200
    assert handled == ["em_1"]


# ── A customer's email reaches the AI ────────────────────────────


def _received(
    *,
    email_id: str = "em_1",
    token: str,
    sender: str = "ana@example.com",
    text: str = "Can you service my furnace next week?",
    dkim: str = "pass",
) -> ReceivedEmail:
    return ReceivedEmail(
        id=email_id,
        sender=sender,
        sender_name="Ana Lopez",
        recipients=(f"reply+{token}@{DOMAIN}",),
        subject="Furnace tune-up",
        text=text,
        message_id="<msg-1@mail.example>",
        dkim=dkim,
        dmarc="unknown",
    )


@pytest.fixture
def inbound(engine, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:  # noqa: ANN001
    """The handler opens its own session on the test DB; the AI and owner alerts are stubbed."""
    state: dict[str, Any] = {"ai_calls": [], "alerts": [], "ai_fails": False}
    monkeypatch.setattr(
        email_inbound, "AsyncSessionLocal", async_sessionmaker(engine, expire_on_commit=False)
    )

    async def _ai(**kwargs: Any) -> str:
        state["ai_calls"].append(kwargs)
        if state["ai_fails"]:
            raise RuntimeError("model down")
        return "Hi Ana,\n\nYes, we can. Here's our booking link.\n\nMike's HVAC"

    async def _alert(
        _db: Any, _business: Any, event: str, body: str, conversation_id: str | None = None
    ) -> None:
        state["alerts"].append((event, body))

    monkeypatch.setattr(email_inbound, "run_chat_turn", _ai)
    monkeypatch.setattr(email_inbound, "notify_owner", _alert)
    return state


async def _committed_business(db: AsyncSession, **settings_json: Any) -> str:
    business = Business(
        id=uuid.uuid4(),
        name="Mike's HVAC",
        timezone="UTC",
        vertical="hvac",
        plan="standard",
        settings_json=dict(settings_json),
    )
    db.add(business)
    token = ensure_reply_token(business)
    await db.commit()
    return token


async def test_a_reply_creates_contact_thread_and_draft(
    db: AsyncSession, inbound: dict[str, Any]
) -> None:
    """A new person emails: they become a contact, the email starts an email
    conversation, the AI (told it's email) drafts an answer that waits for
    approval, and the owner is alerted."""
    token = await _committed_business(db)
    assert await handle_received_email(_received(token=token)) == "drafted"

    customer = (await db.execute(select(Customer))).scalar_one()
    assert (customer.name, customer.email) == ("Ana Lopez", "ana@example.com")
    conv = (await db.execute(select(Conversation))).scalar_one()
    assert (conv.channel, conv.customer_id) == ("email", customer.id)
    assert conv.state_json["email"]["draft"].startswith("Hi Ana")
    assert inbound["ai_calls"][0]["source"] == "email"
    assert "CHANNEL: EMAIL" in inbound["ai_calls"][0]["channel_note"]
    assert inbound["alerts"] and "drafted a reply" in inbound["alerts"][0][1]


async def test_a_second_email_continues_the_thread(
    db: AsyncSession, inbound: dict[str, Any]
) -> None:
    """Their next email within 30 days joins the same conversation; a retried webhook isn't saved twice."""
    token = await _committed_business(db)
    await handle_received_email(_received(token=token, email_id="em_1"))
    assert await handle_received_email(_received(token=token, email_id="em_1")) == "duplicate"
    await handle_received_email(_received(token=token, email_id="em_2", text="Tuesday works"))
    assert len((await db.execute(select(Conversation))).scalars().all()) == 1
    assert (
        len((await db.execute(select(Message).where(Message.direction == "in"))).scalars().all())
        == 2
    )


@pytest.mark.parametrize(
    ("email_kwargs", "outcome"),
    [
        pytest.param({"dkim": "fail"}, "unproven", id="sender-not-proven"),
        pytest.param({"token": "0" * 16}, "not_ours", id="unknown-reply-token"),
    ],
)
async def test_emails_that_are_dropped(
    db: AsyncSession, inbound: dict[str, Any], email_kwargs: dict[str, str], outcome: str
) -> None:
    """Table: emails that never reach the AI, and why (nothing is saved)."""
    token = await _committed_business(db)
    email = _received(**{"token": token, **email_kwargs})
    assert await handle_received_email(email) == outcome
    assert inbound["ai_calls"] == []
    assert (await db.execute(select(Message))).scalars().all() == []


async def test_stop_request_unsubscribes_and_gets_no_answer(
    db: AsyncSession, inbound: dict[str, Any]
) -> None:
    """'Please stop emailing me': they go on the unsubscribe list and the AI doesn't answer."""
    token = await _committed_business(db)
    assert (
        await handle_received_email(_received(token=token, text="Please stop emailing me."))
        == "unsubscribed"
    )
    assert inbound["ai_calls"] == []
    assert (await db.execute(select(EmailUnsubscribe.reason))).scalar_one() == "reply"


async def test_with_approval_off_the_answer_goes_out(
    db: AsyncSession, inbound: dict[str, Any], resend: dict[str, Any]
) -> None:
    """When the owner turned approval off, the AI's answer is sent at once, threaded, and saved."""
    token = await _committed_business(db, **{EMAIL_APPROVAL_KEY: False})
    assert await handle_received_email(_received(token=token)) == "sent"
    assert resend["sent"][0]["subject"] == "Re: Furnace tune-up"
    assert resend["sent"][0]["headers"]["In-Reply-To"] == "<msg-1@mail.example>"
    out = (await db.execute(select(Message).where(Message.direction == "out"))).scalar_one()
    assert out.sender_type == "ai"


async def test_ai_failure_keeps_the_email_and_alerts(
    db: AsyncSession, inbound: dict[str, Any]
) -> None:
    """If the AI fails, the customer's email is still saved and the owner is told to answer it."""
    inbound["ai_fails"] = True
    token = await _committed_business(db)
    assert await handle_received_email(_received(token=token)) == "ai_failed"
    assert len((await db.execute(select(Message))).scalars().all()) == 1
    assert "couldn't draft" in inbound["alerts"][0][1]


# ── The owner sends the draft ────────────────────────────────────


async def _email_conversation(
    db: AsyncSession, business: Business, draft: str | None = "Hi Ana, yes we can."
) -> Conversation:
    conv = Conversation(
        business_id=business.id,
        channel="email",
        status="open",
        state_json={
            "email": {
                "address": "ana@example.com",
                "subject": "Question",
                "last_inbound_message_id": "<m1>",
                "draft": draft,
            }
        },
    )
    db.add(conv)
    await db.flush()
    return conv


@pytest.mark.parametrize(
    ("body", "sender_type"),
    [
        pytest.param("Hi Ana, yes we can.", "ai", id="sent-as-drafted"),
        pytest.param("Hi Ana, yes, Tuesday at 9.", "owner", id="edited-by-owner"),
    ],
)
async def test_sending_the_draft(
    client: AsyncClient,
    db: AsyncSession,
    business: Business,
    resend: dict[str, Any],
    body: str,
    sender_type: str,
) -> None:
    """Send reply: the email goes out threaded; it's saved as the AI's when unchanged,
    as the team member's when edited; the draft is cleared."""
    conv = await _email_conversation(db, business)
    resp = await client.post(
        f"/api/v1/email/conversations/{conv.id}/send-draft", json={"body": body}
    )
    assert resp.status_code == 200
    assert resend["sent"][0]["subject"] == "Re: Question"
    message = (await db.execute(select(Message))).scalar_one()
    assert (message.sender_type, message.body) == (sender_type, body)
    assert conv.state_json["email"]["draft"] is None


async def test_failed_send_keeps_the_draft(
    client: AsyncClient, db: AsyncSession, business: Business, resend: dict[str, Any]
) -> None:
    """If Resend refuses, the owner sees 409 and the draft stays to try again."""
    resend["status"] = 500
    conv = await _email_conversation(db, business)
    resp = await client.post(
        f"/api/v1/email/conversations/{conv.id}/send-draft", json={"body": "Hi"}
    )
    assert resp.status_code == 409
    assert conv.state_json["email"]["draft"] == "Hi Ana, yes we can."


async def test_draft_actions_are_tenant_scoped(
    client: AsyncClient, db: AsyncSession, business: Business, resend: dict[str, Any]
) -> None:
    """Another business's user can't send or discard my draft (404)."""
    conv = await _email_conversation(db, business)
    other = AuthUser(id=uuid.uuid4(), email="x@example.com", business_id=uuid.uuid4(), role="owner")
    app.dependency_overrides[get_current_user] = lambda: other
    assert (
        await client.post(f"/api/v1/email/conversations/{conv.id}/send-draft", json={"body": "x"})
    ).status_code == 404
    assert (
        await client.post(f"/api/v1/email/conversations/{conv.id}/discard-draft")
    ).status_code == 404
    assert resend["sent"] == []


async def test_approval_setting_defaults_on_and_is_owner_only(
    client: AsyncClient, db: AsyncSession, business: Business
) -> None:
    """Approval is on by default; the owner can turn it off; staff can't change it."""
    assert (await client.get("/api/v1/email/settings")).json() == {"replies_need_approval": True}
    assert (
        await client.put("/api/v1/email/settings", json={"replies_need_approval": False})
    ).json() == {"replies_need_approval": False}
    staff = AuthUser(id=uuid.uuid4(), email="s@example.com", business_id=BUSINESS_ID, role="staff")
    app.dependency_overrides[get_current_user] = lambda: staff
    assert (
        await client.put("/api/v1/email/settings", json={"replies_need_approval": True})
    ).status_code == 403


@pytest.mark.parametrize(
    ("answer", "first_name", "expected"),
    [
        pytest.param(
            "Yes, we do tune-ups.",
            "Ana",
            "Hi Ana,\n\nYes, we do tune-ups.\n\nMike's HVAC",
            id="body-only",
        ),
        pytest.param(
            "Hi Ana,\n\n**Yes**, we do.\n\nBest,\nMike's HVAC",
            "Ana",
            "Hi Ana,\n\nYes, we do.\n\nMike's HVAC",
            id="model-added-greeting-markdown-signoff",
        ),
        pytest.param(
            "## Pricing\nAbout $120.",
            None,
            "Hi,\n\nPricing\nAbout $120.\n\nMike's HVAC",
            id="no-name-heading-stripped",
        ),
    ],
)
async def test_format_email_answer(answer: str, first_name: str | None, expected: str) -> None:
    """Table: the AI's raw answer and the email body sent: one greeting, no markdown,
    the business name as the signature."""
    from app.services.email_inbound import format_email_answer

    assert format_email_answer(answer, first_name, "Mike's HVAC") == expected
