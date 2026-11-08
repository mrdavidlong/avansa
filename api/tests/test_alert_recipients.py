"""Tests for the alert list (docs/plans/escalation.md, Phase 2.1).

Covers alert fan-out to the list (app.services.owner_notifications), staff
consent and the contact card (app.services.alert_recipients), the Settings
API (app.api.v1.alerts), and YES/STOP replies (app.api.v1.sms). All sends
are stubbed; nothing leaves the process.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthUser, get_current_user
from app.core.config import settings
from app.core.database import get_db
from app.main import app
from app.models import MAX_ALERT_RECIPIENTS, AlertRecipient, Business, Conversation, User
from app.services.alert_recipients import (
    contact_card,
    record_consent_reply,
    request_consent,
)
from app.services.email import EmailResult
from app.services.owner_notifications import notify_owner, record_delivery_status
from app.services.sms import SmsResult

pytestmark = pytest.mark.asyncio

# The dev-auth fallback signs in as the owner of this business (app/core/auth.py).
BIZ_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")
_ALERT = "Test HVAC: Jane needs a callback - billing. View: https://x/inbox/1"


@pytest.fixture(autouse=True)
def _schema_before_any_model(engine) -> None:  # noqa: ANN001
    """Create the schema before any model is built (see BACKLOG, "SQLite type swap is order-dependent")."""


def _business(business_id: uuid.UUID | None = None, **settings_json) -> Business:
    return Business(
        id=business_id or uuid.uuid4(),
        name="Test HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
        business_phone="+14255550000",
        settings_json={"vapi_phone_number": "+14255557777", **settings_json},
    )


def _person(business: Business, name: str, phone: str | None, **fields) -> AlertRecipient:
    defaults = {"sms_enabled": True, "email_enabled": False, "sms_consent": "granted"}
    defaults.update(fields)
    return AlertRecipient(business_id=business.id, name=name, phone=phone, **defaults)


class _Sends:
    """Stubs send_sms and send_email everywhere alerts use them, and records each call."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, sms_status: str = "sent") -> None:
        self.texts: list[tuple[str, str, str | None]] = []  # (to, body, media_url)
        self.emails: list[tuple[list[str], str]] = []  # (to, subject)

        async def _sms(db, to: str, body: str, media_url: str | None = None) -> SmsResult:  # noqa: ANN001
            self.texts.append((to, body, media_url))
            sid = f"SM_{len(self.texts)}" if sms_status == "sent" else None
            return SmsResult(ok=sms_status == "sent", status=sms_status, sid=sid)

        async def _email(to: list[str], subject: str, text: str) -> EmailResult:
            self.emails.append((to, subject))
            return EmailResult(status="sent", id="em_1")

        monkeypatch.setattr("app.services.owner_notifications.send_sms", _sms)
        monkeypatch.setattr("app.services.alert_recipients.send_sms", _sms)
        monkeypatch.setattr("app.services.owner_notifications.send_email", _email)


# ── Fan-out ──────────────────────────────────────────────────────


async def test_an_alert_texts_everyone_who_said_yes_and_emails_everyone_who_chose_email(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mike and Tom (both consented) get a text each; Sara (email only) gets the email; nobody falls back."""
    sends = _Sends(monkeypatch)
    business = _business()
    conv = Conversation(business_id=business.id, channel="phone", status="open")
    db.add_all(
        [
            business,
            conv,
            _person(business, "Mike", "+12065550001", position=0),
            _person(business, "Tom", "+12065550002", position=1),
            _person(
                business,
                "Sara",
                None,
                sms_enabled=False,
                email_enabled=True,
                email="sara@x.test",
                position=2,
            ),
        ]
    )
    await db.flush()

    await notify_owner(db, business, "escalation", _ALERT, conversation_id=str(conv.id))

    assert [to for to, _, _ in sends.texts] == ["+12065550001", "+12065550002"]
    assert sends.emails == [(["sara@x.test"], "Test HVAC: a customer needs a callback")]
    trace = conv.owner_notifications
    assert [(e["channel"], e["recipient"]) for e in trace] == [
        ("sms", "Mike"),
        ("sms", "Tom"),
        ("email", "Sara"),
    ]
    assert len({e["alert_id"] for e in trace}) == 1
    assert not any(e.get("fallback_status") for e in trace)


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({"sms_consent": "pending"}, id="hasnt-replied-yes"),
        pytest.param({"sms_consent": "declined"}, id="replied-stop"),
        pytest.param({"sms_enabled": False, "takes_live_calls": True}, id="texts-turned-off"),
    ],
)
async def test_people_who_cannot_be_texted_get_no_text(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, fields: dict
) -> None:
    """No YES yet, a STOP, or texts turned off: that person gets no alert text."""
    sends = _Sends(monkeypatch)
    business = _business()
    db.add_all([business, _person(business, "Tom", "+12065550002", **fields)])
    await db.flush()

    await notify_owner(db, business, "lead", "New lead")

    assert sends.texts == []


async def test_an_escalation_that_reaches_nobody_falls_back_to_the_owner_logins(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The only person on the list hasn't replied YES: the escalation is emailed to the owner login instead."""
    sends = _Sends(monkeypatch)
    business = _business()
    conv = Conversation(business_id=business.id, channel="phone", status="open")
    db.add_all(
        [
            business,
            conv,
            _person(business, "Tom", "+12065550002", sms_consent="pending"),
            User(business_id=business.id, email="owner@x.test", role="owner"),
        ]
    )
    await db.flush()

    await notify_owner(db, business, "escalation", _ALERT, conversation_id=str(conv.id))

    assert sends.texts == []
    assert [to for to, _ in sends.emails] == [["owner@x.test"]]
    [entry] = conv.owner_notifications
    assert (entry["status"], entry["fallback_status"]) == ("no_phone", "sent")


async def test_a_lead_that_reaches_nobody_sends_nothing(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only escalations fall back: a lead alert with nobody to text is skipped without an email."""
    sends = _Sends(monkeypatch)
    business = _business()
    db.add_all([business, User(business_id=business.id, email="owner@x.test", role="owner")])
    await db.flush()

    await notify_owner(db, business, "lead", "New lead")

    assert (sends.texts, sends.emails) == ([], [])


@pytest.mark.parametrize(
    ("second_text_outcome", "expected_emails"),
    [
        pytest.param("delivered", 0, id="other-person-got-it"),
        pytest.param("failed", 1, id="both-failed-one-email"),
    ],
)
async def test_a_failed_delivery_falls_back_only_if_the_alert_reached_nobody(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    second_text_outcome: str,
    expected_emails: int,
) -> None:
    """Mike's text failed. If Tom's was delivered, no email; if Tom's failed too, exactly one email."""
    sends = _Sends(monkeypatch)
    business = _business()
    conv = Conversation(business_id=business.id, channel="phone", status="open")
    db.add_all(
        [
            business,
            conv,
            _person(business, "Mike", "+12065550001", position=0),
            _person(business, "Tom", "+12065550002", position=1),
            User(business_id=business.id, email="owner@x.test", role="owner"),
        ]
    )
    await db.flush()
    await notify_owner(db, business, "escalation", _ALERT, conversation_id=str(conv.id))

    await record_delivery_status(db, "SM_2", second_text_outcome, None)
    await record_delivery_status(db, "SM_1", "failed", "30003")

    assert len(sends.emails) == expected_emails


# ── Consent and the contact card ─────────────────────────────────


async def test_consent_request_names_them_and_attaches_the_contact_card(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new person gets "Reply YES" by name, from the business, with the vCard URL attached; the time is saved."""
    sends = _Sends(monkeypatch)
    monkeypatch.setattr(settings, "webhook_url", "https://api.example.com/")
    business = _business()
    tom = _person(business, "Tom", "+12065550002", sms_consent="pending")
    db.add_all([business, tom])
    await db.flush()

    result = await request_consent(db, business, tom)

    assert result is not None and result.status == "sent"
    [(to, body, media_url)] = sends.texts
    assert to == "+12065550002"
    assert body.startswith("Avansa: Hi Tom, Test HVAC added you to its customer alerts")
    assert "Reply YES" in body and "Reply STOP" in body
    assert body.isascii()
    assert media_url == f"https://api.example.com/api/v1/alerts/{business.id}/contact.vcf"
    assert tom.consent_requested_at is not None


async def test_consent_request_without_a_public_url_sends_no_card(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without WEBHOOK_URL there's no public card URL, so the text goes without an attachment."""
    sends = _Sends(monkeypatch)
    monkeypatch.setattr(settings, "webhook_url", None)
    business = _business()
    tom = _person(business, "Tom", "+12065550002", sms_consent="pending")
    db.add_all([business, tom])
    await db.flush()

    await request_consent(db, business, tom)

    assert sends.texts[0][2] is None


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({"phone": None, "sms_enabled": False, "email_enabled": True}, id="no-phone"),
        pytest.param({"sms_enabled": False, "takes_live_calls": True}, id="texts-off"),
        pytest.param({"sms_consent": "granted"}, id="already-said-yes"),
    ],
)
async def test_no_consent_request_when_there_is_nothing_to_ask(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, fields: dict
) -> None:
    """No phone, texts off, or already a YES: nothing is texted and None comes back."""
    sends = _Sends(monkeypatch)
    business = _business()
    fields = {"sms_consent": "pending", **fields}
    phone = fields.pop("phone", "+12065550002")
    person = _person(business, "Tom", phone, **fields)
    db.add_all([business, person])
    await db.flush()

    assert await request_consent(db, business, person) is None
    assert sends.texts == []


async def test_yes_grants_consent_on_every_list_with_that_number(db: AsyncSession) -> None:
    """Tom is on two businesses' lists; his YES grants both and names both for the reply."""
    first, second = _business(), _business()
    second.name = "Other Plumbing"
    db.add_all(
        [
            first,
            second,
            _person(first, "Tom", "+12065550002", sms_consent="pending"),
            _person(second, "Tom", "+12065550002", sms_consent="declined"),
            _person(first, "Sara", "+12065550003", sms_consent="pending"),
        ]
    )
    await db.flush()

    joined = await record_consent_reply(db, "+12065550002", granted=True)

    assert joined == ["Other Plumbing", "Test HVAC"]
    states = dict(
        (
            await db.execute(
                select(AlertRecipient.name, AlertRecipient.sms_consent).where(
                    AlertRecipient.phone == "+12065550003"
                )
            )
        ).all()
    )
    assert states == {"Sara": "pending"}


@pytest.mark.parametrize(
    ("start_state", "granted", "expected_state", "expect_change"),
    [
        pytest.param("granted", False, "declined", True, id="stop-declines"),
        pytest.param("granted", True, "granted", False, id="yes-again-changes-nothing"),
    ],
)
async def test_consent_replies(
    db: AsyncSession, start_state: str, granted: bool, expected_state: str, expect_change: bool
) -> None:
    """STOP turns a YES into declined; a second YES changes nothing and names no business."""
    business = _business()
    tom = _person(business, "Tom", "+12065550002", sms_consent=start_state)
    db.add_all([business, tom])
    await db.flush()

    joined = await record_consent_reply(db, "+12065550002", granted=granted)

    assert tom.sms_consent == expected_state
    assert bool(joined) is expect_change


async def test_a_reply_from_an_unknown_number_changes_nothing(db: AsyncSession) -> None:
    """A YES from a number on no list returns no businesses."""
    assert await record_consent_reply(db, "+19995550000", granted=True) == []


async def test_contact_card_lists_both_numbers_and_escapes_the_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The vCard has the business name (comma escaped), the alert-texting number and the AI line."""
    monkeypatch.setattr(settings, "twilio_from_number", "+14255559999")
    business = _business()
    business.name = "Smith, Jones Plumbing"

    card = contact_card(business)

    assert card.startswith("BEGIN:VCARD\r\nVERSION:3.0\r\n")
    assert "FN:Avansa - Smith\\, Jones Plumbing Alerts" in card
    assert "TEL;TYPE=CELL;TYPE=VOICE:+14255559999" in card
    assert "TEL;TYPE=CELL;TYPE=VOICE:+14255557777" in card
    assert card.endswith("END:VCARD\r\n")


async def test_contact_card_lists_one_number_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """When the AI line is the alert-texting number, it appears once."""
    monkeypatch.setattr(settings, "twilio_from_number", "+14255557777")

    assert contact_card(_business()).count("TEL;") == 1


# ── Settings API ─────────────────────────────────────────────────


@pytest_asyncio.fixture
async def client(db: AsyncSession) -> AsyncIterator[AsyncClient]:
    """A client signed in as the dev owner of BIZ_ID, against the test DB."""

    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield db

    app.dependency_overrides[get_db] = _override_db
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield ac
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest_asyncio.fixture
async def biz(db: AsyncSession) -> Business:
    business = _business(BIZ_ID)
    db.add(business)
    await db.flush()
    return business


async def test_owner_adds_people_in_order_and_each_gets_asked_for_consent(
    client: AsyncClient, biz: Business, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two people added: phone normalized, consent pending, a "Reply YES" text each, positions 0 then 1."""
    sends = _Sends(monkeypatch)

    first = await client.post(
        "/api/v1/alerts/recipients", json={"name": "Mike", "phone": "(206) 555-0001"}
    )
    second = await client.post(
        "/api/v1/alerts/recipients",
        json={
            "name": "Sara",
            "phone": "206-555-0003",
            "email": "Sara@X.test",
            "email_enabled": True,
        },
    )

    assert (first.status_code, second.status_code) == (201, 201)
    assert first.json()["phone"] == "+12065550001"
    assert first.json()["sms_consent"] == "pending"
    assert second.json()["email"] == "sara@x.test"
    assert [first.json()["position"], second.json()["position"]] == [0, 1]
    assert [to for to, _, _ in sends.texts] == ["+12065550001", "+12065550003"]
    listed = (await client.get("/api/v1/alerts/recipients")).json()
    assert [p["name"] for p in listed] == ["Mike", "Sara"]


@pytest.mark.parametrize(
    ("body", "message"),
    [
        pytest.param({"name": "  ", "phone": "2065550001"}, "Name is required", id="blank-name"),
        pytest.param({"name": "Tom", "phone": "12"}, "isn't a valid phone number", id="bad-phone"),
        pytest.param(
            {"name": "Tom", "phone": "2065550001", "email": "not-an-email"},
            "isn't a valid email",
            id="bad-email",
        ),
        pytest.param({"name": "Tom"}, "Text alerts need a phone number", id="texts-without-phone"),
        pytest.param(
            {"name": "Tom", "sms_enabled": False, "email_enabled": True},
            "Email alerts need an email",
            id="email-without-address",
        ),
        pytest.param(
            {"name": "Tom", "phone": "2065550001", "sms_enabled": False},
            "at least one way",
            id="no-channel",
        ),
        pytest.param(
            {
                "name": "Tom",
                "email": "t@x.test",
                "sms_enabled": False,
                "email_enabled": True,
                "takes_live_calls": True,
            },
            "needs a phone number",
            id="live-calls-without-phone",
        ),
        pytest.param(
            {"name": "Front desk", "phone": "425-555-0000", "takes_live_calls": True},
            "personal cell",
            id="live-calls-to-the-business-line",
        ),
        pytest.param(
            {"name": "AI", "phone": "425-555-7777", "takes_live_calls": True},
            "personal cell",
            id="live-calls-to-the-ai-line",
        ),
    ],
)
async def test_invalid_people_are_rejected_with_a_clear_reason(
    client: AsyncClient, biz: Business, monkeypatch: pytest.MonkeyPatch, body: dict, message: str
) -> None:
    """Each invalid entry gets a 422 that says what's wrong; nothing is texted."""
    sends = _Sends(monkeypatch)

    response = await client.post("/api/v1/alerts/recipients", json=body)

    assert response.status_code == 422
    assert message in str(response.json()["detail"])
    assert sends.texts == []


async def test_the_same_phone_cannot_be_on_the_list_twice(
    client: AsyncClient, biz: Business, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second person with Mike's number (in another format) is rejected."""
    _Sends(monkeypatch)
    await client.post("/api/v1/alerts/recipients", json={"name": "Mike", "phone": "2065550001"})

    response = await client.post(
        "/api/v1/alerts/recipients", json={"name": "Mike 2", "phone": "+1 (206) 555-0001"}
    )

    assert response.status_code == 422
    assert "already has that phone number" in response.json()["detail"]


async def test_the_list_holds_at_most_ten_people(
    client: AsyncClient, biz: Business, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With MAX_ALERT_RECIPIENTS people already on the list, adding one more is rejected."""
    _Sends(monkeypatch)
    db.add_all(
        [_person(biz, f"P{n}", f"+1206555{n:04d}", position=n) for n in range(MAX_ALERT_RECIPIENTS)]
    )
    await db.flush()

    response = await client.post(
        "/api/v1/alerts/recipients", json={"name": "One more", "phone": "2065559999"}
    )

    assert response.status_code == 422
    assert "at most" in response.json()["detail"]


@pytest.mark.parametrize(
    ("new_phone", "expected_consent", "expected_texts"),
    [
        pytest.param("206-555-0009", "pending", 1, id="new-number-needs-a-new-yes"),
        pytest.param("(206) 555-0001", "granted", 0, id="same-number-keeps-its-yes"),
    ],
)
async def test_editing_a_person_resets_consent_only_when_the_number_changes(
    client: AsyncClient,
    biz: Business,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    new_phone: str,
    expected_consent: str,
    expected_texts: int,
) -> None:
    """A changed number goes back to pending and is asked again; the same number keeps its YES."""
    sends = _Sends(monkeypatch)
    mike = _person(biz, "Mike", "+12065550001")
    db.add(mike)
    await db.flush()

    response = await client.patch(
        f"/api/v1/alerts/recipients/{mike.id}", json={"name": "Mike B", "phone": new_phone}
    )

    assert response.status_code == 200
    assert response.json()["name"] == "Mike B"
    assert response.json()["sms_consent"] == expected_consent
    assert len(sends.texts) == expected_texts


@pytest.mark.parametrize("method", ["patch", "delete", "post-consent"])
async def test_another_businesss_person_is_not_found(
    client: AsyncClient, biz: Business, db: AsyncSession, method: str
) -> None:
    """Tenant isolation: editing, deleting or re-asking someone on another business's list is a 404."""
    other = _business()
    theirs = _person(other, "Theirs", "+12065550099", sms_consent="pending")
    db.add_all([other, theirs])
    await db.flush()
    url = f"/api/v1/alerts/recipients/{theirs.id}"

    if method == "patch":
        response = await client.patch(url, json={"name": "Mine now", "phone": "2065550099"})
    elif method == "delete":
        response = await client.delete(url)
    else:
        response = await client.post(f"{url}/request-consent")

    assert response.status_code == 404


async def test_owner_deletes_a_person(client: AsyncClient, biz: Business, db: AsyncSession) -> None:
    """DELETE removes them from the list."""
    mike = _person(biz, "Mike", "+12065550001")
    db.add(mike)
    await db.flush()

    assert (await client.delete(f"/api/v1/alerts/recipients/{mike.id}")).status_code == 204
    assert (await client.get("/api/v1/alerts/recipients")).json() == []


async def test_reordering_the_list(client: AsyncClient, biz: Business, db: AsyncSession) -> None:
    """Sending the ids in a new order rewrites positions in that order."""
    a, b, c = (_person(biz, n, f"+120655500{i:02d}", position=i) for i, n in enumerate("ABC"))
    db.add_all([a, b, c])
    await db.flush()

    response = await client.put(
        "/api/v1/alerts/recipients/order", json={"ids": [str(c.id), str(a.id), str(b.id)]}
    )

    assert response.status_code == 200
    assert [p["name"] for p in response.json()] == ["C", "A", "B"]
    assert [p["position"] for p in response.json()] == [0, 1, 2]


@pytest.mark.parametrize("shape", ["missing-one", "duplicate"])
async def test_reordering_needs_every_person_exactly_once(
    client: AsyncClient, biz: Business, db: AsyncSession, shape: str
) -> None:
    """Leaving someone out, or sending one twice, is a 422 and changes nothing."""
    a, b = (
        _person(biz, "A", "+12065550010", position=0),
        _person(biz, "B", "+12065550011", position=1),
    )
    db.add_all([a, b])
    await db.flush()
    ids = [str(a.id)] if shape == "missing-one" else [str(a.id), str(a.id)]

    response = await client.put("/api/v1/alerts/recipients/order", json={"ids": ids})

    assert response.status_code == 422


async def test_reasking_someone_who_already_said_yes_is_rejected(
    client: AsyncClient, biz: Business, db: AsyncSession
) -> None:
    """The "Reply YES" text is only re-sent to someone who hasn't said yes."""
    mike = _person(biz, "Mike", "+12065550001")
    db.add(mike)
    await db.flush()

    response = await client.post(f"/api/v1/alerts/recipients/{mike.id}/request-consent")

    assert response.status_code == 422


async def test_staff_can_read_the_list_but_not_change_it(
    client: AsyncClient, biz: Business
) -> None:
    """A staff login sees the list (200) but gets 403 on add."""

    async def _staff() -> AuthUser:
        return AuthUser(id=uuid.uuid4(), email="tech@x.test", business_id=BIZ_ID, role="staff")

    app.dependency_overrides[get_current_user] = _staff
    try:
        assert (await client.get("/api/v1/alerts/recipients")).status_code == 200
        response = await client.post(
            "/api/v1/alerts/recipients", json={"name": "Tom", "phone": "2065550002"}
        )
        assert response.status_code == 403
    finally:
        app.dependency_overrides.pop(get_current_user, None)


# ── Emergency rules API ──────────────────────────────────────────


async def test_emergency_rules_start_as_the_vertical_defaults(
    client: AsyncClient, biz: Business
) -> None:
    """An HVAC business with no own list sees the universal 911 rule plus the HVAC defaults, marked default."""
    body = (await client.get("/api/v1/alerts/emergency-rules")).json()

    assert body["is_default"] is True
    assert body["universal"][0]["safety"] == "Please call 911 right now."
    assert body["rules"][0]["symptom"] == "a gas smell or a suspected gas leak"


async def test_saving_own_emergency_rules_replaces_the_defaults_and_redeploys_voice(
    client: AsyncClient, biz: Business, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner's list is saved (blank symptoms dropped, blank safety → none) and the phone assistant is redeployed."""
    deployed: list[str] = []

    async def _deploy(self, business_id: str, db) -> None:  # noqa: ANN001
        deployed.append(business_id)

    monkeypatch.setattr("app.agents.config.AgentConfigService.deploy_to_vapi", _deploy)
    biz.settings_json = {**biz.settings_json, "vapi_assistant_id": "asst_1"}

    response = await client.put(
        "/api/v1/alerts/emergency-rules",
        json={
            "rules": [
                {"symptom": "boiler banging", "safety": "  "},
                {"symptom": "  ", "safety": "x"},
            ]
        },
    )

    assert response.status_code == 200
    assert response.json()["is_default"] is False
    assert response.json()["rules"] == [{"symptom": "boiler banging", "safety": None}]
    assert deployed == [str(BIZ_ID)]


async def test_a_failed_voice_redeploy_does_not_fail_the_save(
    client: AsyncClient, biz: Business, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Vapi is down: the rules still save (200) and web chat uses them; the error is only logged."""

    async def _deploy(self, business_id: str, db) -> None:  # noqa: ANN001
        raise RuntimeError("vapi down")

    monkeypatch.setattr("app.agents.config.AgentConfigService.deploy_to_vapi", _deploy)
    biz.settings_json = {**biz.settings_json, "vapi_assistant_id": "asst_1"}

    response = await client.put(
        "/api/v1/alerts/emergency-rules", json={"rules": [{"symptom": "flood"}]}
    )

    assert response.status_code == 200
    assert response.json()["rules"] == [{"symptom": "flood", "safety": None}]


async def test_saving_null_restores_the_defaults(client: AsyncClient, biz: Business) -> None:
    """After an own list, saving null goes back to the HVAC defaults."""
    await client.put("/api/v1/alerts/emergency-rules", json={"rules": [{"symptom": "flood"}]})

    body = (await client.put("/api/v1/alerts/emergency-rules", json={"rules": None})).json()

    assert body["is_default"] is True
    assert body["rules"][0]["symptom"] == "a gas smell or a suspected gas leak"


# ── Public contact card and inbound replies ─────────────────────


async def test_contact_card_endpoint_is_public(client: AsyncClient, biz: Business) -> None:
    """Twilio fetches the card without auth: 200, text/vcard, the business name inside."""
    app.dependency_overrides[get_current_user] = lambda: (_ for _ in ()).throw(
        AssertionError("auth used")
    )
    try:
        response = await client.get(f"/api/v1/alerts/{BIZ_ID}/contact.vcf")
    finally:
        app.dependency_overrides.pop(get_current_user, None)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/vcard")
    assert "Test HVAC" in response.text


async def test_contact_card_for_an_unknown_business_is_404(client: AsyncClient) -> None:
    assert (await client.get(f"/api/v1/alerts/{uuid.uuid4()}/contact.vcf")).status_code == 404


@pytest.mark.parametrize(
    ("keyword", "expected_state", "reply_part"),
    [
        pytest.param("YES", "granted", "customer alerts for Test HVAC", id="yes"),
        pytest.param("Stop", "declined", "unsubscribed", id="stop"),
    ],
)
async def test_inbound_yes_and_stop_update_consent(
    client: AsyncClient,
    biz: Business,
    db: AsyncSession,
    keyword: str,
    expected_state: str,
    reply_part: str,
) -> None:
    """A text back from Tom: YES grants (the reply names the business), STOP declines."""
    tom = _person(biz, "Tom", "+12065550002", sms_consent="pending")
    db.add(tom)
    await db.flush()

    response = await client.post(
        "/api/v1/sms/inbound", data={"From": "+12065550002", "To": "+14255559999", "Body": keyword}
    )

    assert response.status_code == 200
    assert reply_part in response.text
    assert tom.sms_consent == expected_state
