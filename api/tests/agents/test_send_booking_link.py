"""Tests for the send_booking_link agent tool and its gating.

Covers:
  - business_booking_link_url() single-source-of-truth gating.
  - get_tools() exposes send_booking_link only when the SMS flag is set.
  - render_vapi_assistant() includes/excludes the tool schema accordingly.
  - The tool: refuses when disabled, respects opt-outs (enforced in send_sms
    against the sms_opt_outs ledger), shares the link inline
    in web chat, and on a phone-call success writes a tool log + an outbound
    Message + a consent marker.

The phone-call success test stubs send_sms() so it never hits the network and
doesn't depend on whether Twilio creds happen to be loaded from .env.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.config import AgentConfigService
from app.agents.context import (
    current_business_id,
    current_conversation_id,
    current_source,
    db_session,
)
from app.agents.tools import get_tools
from app.agents.tools.messaging import send_booking_link
from app.models import (
    ALL_SENDING_NUMBERS,
    Agent,
    Business,
    Conversation,
    Customer,
    Message,
    SmsOptOut,
    ToolLog,
    business_booking_link_url,
)
from app.services.sms import SmsResult

# ── helper gating (sync) ─────────────────────────────────────────


def _biz(**settings_json) -> Business:
    return Business(
        name="Mike's HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
        settings_json=settings_json,
    )


def test_booking_link_url_none_when_not_sms_mode() -> None:
    # URL present but the mode isn't booking_link → never surfaced.
    assert (
        business_booking_link_url(_biz(booking_mode="calendar", booking_link_url="https://x.co"))
        is None
    )
    assert (
        business_booking_link_url(_biz(booking_link_url="https://x.co")) is None
    )  # defaults to "none"


def test_booking_link_url_none_when_url_missing() -> None:
    assert business_booking_link_url(_biz(booking_mode="booking_link")) is None


def test_booking_link_url_returned_when_sms_mode_and_set() -> None:
    biz = _biz(booking_mode="booking_link", booking_link_url=" https://cal.com/mike ")
    assert business_booking_link_url(biz) == "https://cal.com/mike"


def test_booking_link_url_handles_none() -> None:
    assert business_booking_link_url(None) is None


# ── get_tools gating ─────────────────────────────────────────────


def test_get_tools_includes_send_booking_link_for_sms_mode() -> None:
    names = {t.name for t in get_tools(mode="booking_link")}
    assert "send_booking_link" in names


def test_get_tools_excludes_send_booking_link_for_other_modes() -> None:
    for mode in ("none", "preferred_time", "calendar"):
        assert "send_booking_link" not in {t.name for t in get_tools(mode=mode)}


# ── async tool + render tests ────────────────────────────────────


async def _seed(
    db: AsyncSession,
    *,
    sms_on: bool,
    url: str = "https://cal.com/mike",
    with_customer: bool = True,
    opt_out: bool = False,
    customer_name: str = "Pat",
) -> tuple[uuid.UUID, uuid.UUID]:
    business_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    settings_json: dict = {"hours": {}, "booking_mode": "none"}
    if sms_on:
        settings_json["booking_mode"] = "booking_link"
        settings_json["booking_link_url"] = url
    db.add(
        Business(
            id=business_id,
            name="Mike's HVAC",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="standard",
            settings_json=settings_json,
        )
    )
    customer_id = None
    if with_customer:
        customer_id = uuid.uuid4()
        db.add(
            Customer(
                id=customer_id,
                business_id=business_id,
                name=customer_name,
                phone="+14255550100",
                preferences_json={},
            )
        )
        if opt_out:
            # Wildcard sending number so the fixture doesn't depend on whether a
            # TWILIO_FROM_NUMBER happens to be loaded from .env.
            db.add(SmsOptOut(phone="+14255550100", from_number=ALL_SENDING_NUMBERS))
    db.add(
        Conversation(
            id=conversation_id,
            business_id=business_id,
            customer_id=customer_id,
            channel="phone",
            status="open",
        )
    )
    await db.flush()
    return business_id, conversation_id


def _ctx(
    business_id: uuid.UUID,
    conversation_id: uuid.UUID,
    db: AsyncSession,
    source: str = "vapi_inbound",
):
    # Default to a voice source so the SMS path is exercised; pass
    # source="web_chat" to test the inline-link path.
    return (
        db_session.set(db),
        current_business_id.set(str(business_id)),
        current_conversation_id.set(str(conversation_id)),
        current_source.set(source),
    )


def _reset(tokens) -> None:
    db_session.reset(tokens[0])
    current_business_id.reset(tokens[1])
    current_conversation_id.reset(tokens[2])
    current_source.reset(tokens[3])


@pytest.mark.asyncio
async def test_send_booking_link_refuses_when_disabled(db: AsyncSession) -> None:
    business_id, conversation_id = await _seed(db, sms_on=False)
    tokens = _ctx(business_id, conversation_id, db)
    try:
        result = await send_booking_link.ainvoke({})
    finally:
        _reset(tokens)

    assert "isn't enabled" in result
    # No outbound message should be created when the feature is off.
    msgs = (await db.execute(select(Message))).scalars().all()
    assert msgs == []


@pytest.mark.asyncio
async def test_send_booking_link_success_writes_message_and_consent(
    db: AsyncSession, monkeypatch
) -> None:
    # Stub the sender so the success path is hermetic — otherwise the result
    # depends on whether real Twilio creds happen to be loaded from .env
    # (which differs by working directory and would make a live API call).
    async def _fake_send_sms(db, to: str, body: str, *, customer_of=None):
        return SmsResult(ok=True, status="sent", sid="SM_test")

    monkeypatch.setattr("app.agents.tools.messaging.send_sms", _fake_send_sms)

    business_id, conversation_id = await _seed(db, sms_on=True)
    tokens = _ctx(business_id, conversation_id, db)
    try:
        result = await send_booking_link.ainvoke({})
    finally:
        _reset(tokens)

    assert "texted" in result.lower()

    # Outbound Message logged in the conversation thread.
    msgs = (await db.execute(select(Message))).scalars().all()
    assert len(msgs) == 1
    assert msgs[0].direction == "out"
    assert "https://cal.com/mike" in msgs[0].body
    assert "Reply STOP" in msgs[0].body

    # Consent recorded on the customer.
    customer = (await db.execute(select(Customer))).scalars().one()
    assert customer.preferences_json.get("sms_consent", {}).get("basis") == "verbal, inbound call"

    # Tool log written, capturing the send status + SID from the sender.
    logs = (
        (await db.execute(select(ToolLog).where(ToolLog.tool_name == "send_booking_link")))
        .scalars()
        .all()
    )
    assert len(logs) == 1
    assert logs[0].output_json["status"] == "sent"
    assert logs[0].output_json["sid"] == "SM_test"


@pytest.mark.asyncio
async def test_send_booking_link_skipped_no_creds_does_not_confirm(
    db: AsyncSession, monkeypatch
) -> None:
    # When Twilio creds are unset the sender no-ops with status=skipped_no_creds
    # (ok=True so flows don't crash). The tool must NOT tell the agent the link
    # was texted — nothing was delivered (trust P0). No outbound Message or
    # consent marker should be written either.
    async def _fake_send_sms(db, to: str, body: str, *, customer_of=None):
        return SmsResult(ok=True, status="skipped_no_creds")

    monkeypatch.setattr("app.agents.tools.messaging.send_sms", _fake_send_sms)

    business_id, conversation_id = await _seed(db, sms_on=True)
    tokens = _ctx(business_id, conversation_id, db)
    try:
        result = await send_booking_link.ainvoke({})
    finally:
        _reset(tokens)

    assert "texted" not in result.lower()
    assert "couldn't send" in result.lower()

    # No outbound Message and no consent marker on a send that never went out.
    msgs = (await db.execute(select(Message))).scalars().all()
    assert msgs == []
    customer = (await db.execute(select(Customer))).scalars().one()
    assert "sms_consent" not in (customer.preferences_json or {})

    # Tool log still records the attempt + its (non-sent) status.
    logs = (
        (await db.execute(select(ToolLog).where(ToolLog.tool_name == "send_booking_link")))
        .scalars()
        .all()
    )
    assert len(logs) == 1
    assert logs[0].output_json["status"] == "skipped_no_creds"


@pytest.mark.asyncio
async def test_send_booking_link_web_chat_shares_link_inline(db: AsyncSession) -> None:
    # In web chat the tool returns the link to paste inline — no SMS, no Message,
    # no consent marker, and no phone number required.
    business_id, conversation_id = await _seed(db, sms_on=True, with_customer=False)
    tokens = _ctx(business_id, conversation_id, db, source="web_chat")
    try:
        result = await send_booking_link.ainvoke({})
    finally:
        _reset(tokens)

    assert "https://cal.com/mike" in result
    assert "texted" not in result.lower()

    # No outbound SMS Message is logged in web chat.
    msgs = (await db.execute(select(Message))).scalars().all()
    assert msgs == []

    # Tool log records the inline-share status.
    logs = (
        (await db.execute(select(ToolLog).where(ToolLog.tool_name == "send_booking_link")))
        .scalars()
        .all()
    )
    assert len(logs) == 1
    assert logs[0].output_json["status"] == "shared_in_chat"


@pytest.mark.asyncio
async def test_send_booking_link_explicit_number_is_one_off(db: AsyncSession, monkeypatch) -> None:
    # An explicit customer_phone is a one-off destination for THIS text only — it
    # texts that number but must NOT overwrite the number on file. Persisting a
    # changed number is update_customer_contact's job, not this tool's.
    sent_to: dict = {}

    async def _fake_send_sms(db, to: str, body: str, *, customer_of=None):
        sent_to["to"] = to
        return SmsResult(ok=True, status="sent", sid="SM_test")

    monkeypatch.setattr("app.agents.tools.messaging.send_sms", _fake_send_sms)

    business_id, conversation_id = await _seed(db, sms_on=True)
    tokens = _ctx(business_id, conversation_id, db)
    try:
        result = await send_booking_link.ainvoke({"customer_phone": "4258308220"})
    finally:
        _reset(tokens)

    assert "texted" in result.lower()
    assert sent_to["to"] == "+14258308220"  # texted the one-off number, normalized

    # The number on file is unchanged — a one-off send never mutates the customer.
    customer = (await db.execute(select(Customer))).scalars().one()
    assert customer.phone == "+14255550100"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("customer_name", "expected_opening"),
    [
        ("Pat", "Hi Pat, it's Mike's HVAC."),
        # Regression (2026-10-02): a record saved as "unknown" texted "Hi unknown".
        ("unknown", "Hi, it's Mike's HVAC."),
        ("N/A", "Hi, it's Mike's HVAC."),
    ],
)
async def test_send_booking_link_greets_only_a_real_name(
    db: AsyncSession, monkeypatch, customer_name: str, expected_opening: str
) -> None:
    sent: dict = {}

    async def _fake_send_sms(db, to: str, body: str, *, customer_of=None):
        sent["body"] = body
        return SmsResult(ok=True, status="sent", sid="SM_test")

    monkeypatch.setattr("app.agents.tools.messaging.send_sms", _fake_send_sms)

    business_id, conversation_id = await _seed(db, sms_on=True, customer_name=customer_name)
    tokens = _ctx(business_id, conversation_id, db)
    try:
        await send_booking_link.ainvoke({})
    finally:
        _reset(tokens)

    assert sent["body"].startswith(expected_opening)


@pytest.mark.asyncio
async def test_send_booking_link_respects_opt_out(db: AsyncSession) -> None:
    # Deliberately NOT stubbing send_sms: the opt-out is enforced inside it, so
    # this exercises the real boundary check. The customer record carries no
    # opt-out marker of its own — the ledger is the only source — and its phone
    # is stored as "(425) 555-0100" against a "+14255550100" opt-out, so this
    # also covers format-independent matching.
    business_id, conversation_id = await _seed(db, sms_on=True, opt_out=True)
    tokens = _ctx(business_id, conversation_id, db)
    try:
        result = await send_booking_link.ainvoke({})
    finally:
        _reset(tokens)

    assert "opted out" in result.lower()
    msgs = (await db.execute(select(Message))).scalars().all()
    assert msgs == []

    # The refusal is logged as opted_out, distinct from a delivery failure.
    logs = (
        (await db.execute(select(ToolLog).where(ToolLog.tool_name == "send_booking_link")))
        .scalars()
        .all()
    )
    assert len(logs) == 1
    assert logs[0].output_json["status"] == "opted_out"


@pytest.mark.asyncio
async def test_send_booking_link_opt_out_survives_duplicate_customer_row(
    db: AsyncSession,
) -> None:
    """Regression: an opt-out must outlive the Customer row it was made against.

    Customer dedupe matches phone strings exactly (lead_tools), so one person who
    gives their number in a new format gets a brand-new Customer row. When the
    opt-out lived on that row, the new row had no flag and we texted someone who
    had said STOP. Keyed on the phone number, the ledger still matches.
    """
    business_id, conversation_id = await _seed(db, sms_on=True, opt_out=True)

    # A second row for the same human, differently formatted — what dedupe
    # creates on the next call — pointed at by a fresh conversation.
    duplicate_id = uuid.uuid4()
    db.add(
        Customer(
            id=duplicate_id,
            business_id=business_id,
            name="Pat",
            phone="+14255550100",
            preferences_json={},
        )
    )
    new_conversation_id = uuid.uuid4()
    db.add(
        Conversation(
            id=new_conversation_id,
            business_id=business_id,
            customer_id=duplicate_id,
            channel="phone",
            status="open",
        )
    )
    await db.flush()

    tokens = _ctx(business_id, new_conversation_id, db)
    try:
        result = await send_booking_link.ainvoke({})
    finally:
        _reset(tokens)

    assert "opted out" in result.lower()
    assert (await db.execute(select(Message))).scalars().all() == []


@pytest.mark.asyncio
async def test_send_booking_link_needs_a_number(db: AsyncSession) -> None:
    business_id, conversation_id = await _seed(db, sms_on=True, with_customer=False)
    tokens = _ctx(business_id, conversation_id, db)
    try:
        result = await send_booking_link.ainvoke({})
    finally:
        _reset(tokens)

    assert "mobile number" in result.lower()


@pytest.mark.asyncio
async def test_render_vapi_includes_tool_when_enabled(db: AsyncSession) -> None:
    business_id, _ = await _seed(db, sms_on=True)
    db.add(Agent(business_id=business_id, type="concierge", voice_agent_enabled=True))
    await db.flush()

    assistant = await AgentConfigService().render_vapi_assistant(str(business_id), db)
    tool_names = {t["function"]["name"] for t in assistant["model"]["tools"]}
    assert "send_booking_link" in tool_names


@pytest.mark.asyncio
async def test_render_vapi_excludes_tool_when_disabled(db: AsyncSession) -> None:
    business_id, _ = await _seed(db, sms_on=False)
    db.add(Agent(business_id=business_id, type="concierge", voice_agent_enabled=True))
    await db.flush()

    assistant = await AgentConfigService().render_vapi_assistant(str(business_id), db)
    tool_names = {t["function"]["name"] for t in assistant["model"]["tools"]}
    assert "send_booking_link" not in tool_names


# ── With the real send_sms (Twilio creds blanked, so nothing leaves) ─────────


def _blank_twilio(monkeypatch: pytest.MonkeyPatch) -> None:
    """No Twilio creds: a text that clears every rule comes back skipped_no_creds."""
    from app.services import sms as sms_module

    monkeypatch.setattr(sms_module.settings, "twilio_account_sid", None, raising=False)
    monkeypatch.setattr(sms_module.settings, "twilio_auth_token", None, raising=False)
    monkeypatch.setattr(sms_module.settings, "twilio_from_number", None, raising=False)


async def _turn_on_test_mode(db: AsyncSession, business_id: uuid.UUID) -> None:
    business = await db.get(Business, business_id)
    business.settings_json = {**business.settings_json, "sms_test_mode": True}
    await db.flush()


@pytest.mark.asyncio
async def test_phone_call_texts_link_by_default(db: AsyncSession, monkeypatch) -> None:
    """Booking-link business on default settings, caller on a phone call: test mode doesn't
    hold the text back; it reaches the Twilio step (skipped_no_creds here)."""
    _blank_twilio(monkeypatch)
    business_id, conversation_id = await _seed(db, sms_on=True)
    tokens = _ctx(business_id, conversation_id, db)
    try:
        await send_booking_link.ainvoke({})
    finally:
        _reset(tokens)
    log = (await db.execute(select(ToolLog).where(ToolLog.tool_name == "send_booking_link"))).scalars().one()
    assert log.output_json["status"] == "skipped_no_creds"


@pytest.mark.asyncio
async def test_phone_call_in_test_mode_holds_text(db: AsyncSession, monkeypatch) -> None:
    """Owner turned test mode on, caller isn't on the team list: no text, and the agent
    is told it couldn't send rather than that it texted."""
    _blank_twilio(monkeypatch)
    business_id, conversation_id = await _seed(db, sms_on=True)
    await _turn_on_test_mode(db, business_id)
    tokens = _ctx(business_id, conversation_id, db)
    try:
        result = await send_booking_link.ainvoke({})
    finally:
        _reset(tokens)
    assert "couldn't send" in result.lower()
    log = (await db.execute(select(ToolLog).where(ToolLog.tool_name == "send_booking_link"))).scalars().one()
    assert log.output_json["status"] == "suppressed_test_mode"


@pytest.mark.asyncio
async def test_web_chat_shares_link_even_in_test_mode(db: AsyncSession, monkeypatch) -> None:
    """Web chat on a booking-link business with test mode on: nothing is texted, so test
    mode doesn't apply, and the link still goes straight into the chat reply."""
    _blank_twilio(monkeypatch)
    business_id, conversation_id = await _seed(db, sms_on=True, with_customer=False)
    await _turn_on_test_mode(db, business_id)
    tokens = _ctx(business_id, conversation_id, db, source="web_chat")
    try:
        result = await send_booking_link.ainvoke({})
    finally:
        _reset(tokens)
    assert "https://cal.com/mike" in result
    log = (await db.execute(select(ToolLog).where(ToolLog.tool_name == "send_booking_link"))).scalars().one()
    assert log.output_json["status"] == "shared_in_chat"
