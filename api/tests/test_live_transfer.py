"""Tests for live transfer (docs/plans/escalation.md, Phase 3).

The AI's transfer_to_team tool has Vapi transfer the caller to our bridge
number, whose call script rings the team one at a time with call screening,
then falls back to an urgent alert. Vapi's live call control, texts and the
Vapi redeploy are all stubbed; nothing leaves the process.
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

from app.agents.config import AgentConfigService
from app.agents.context import (
    current_business_id,
    current_caller_number,
    current_control_url,
    current_conversation_id,
    current_source,
    db_session,
)
from app.agents.tools.messaging import handoff_to_human
from app.agents.tools.transfer import transfer_to_team
from app.core.config import settings
from app.core.database import get_db
from app.main import app
from app.models import Agent, AlertRecipient, Business, Conversation, Customer, ScheduledTask
from app.services import business_hours, escalation_jobs, live_transfer
from app.services.live_transfer import (
    HANDOVER_CHECK_KIND,
    HANDOVER_SECONDS,
    RING_SECONDS,
    TRANSFER_KEY,
    people_to_ring,
    transfer_allowed_now,
)
from app.services.scheduler import DueTask
from app.services.sms import SmsResult

pytestmark = pytest.mark.asyncio

# The dev-auth fallback signs in as the owner of this business (app/core/auth.py).
BIZ_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")
_AI_LINE = "+14255557777"  # the business's Avansa number: caller ID when the team is rung
_BRIDGE = "+14255558888"  # Avansa's live-transfer bridge number
_CALLER = "+12065550100"  # the customer on the line
_CONTROL = "https://phone-call-websocket.example.com/call_1/control"  # Vapi's live-control URL
_TOM, _SARA, _RAJ, _ANN = "+12065550002", "+12065550003", "+12065550004", "+12065550005"


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """A public webhook URL, Twilio creds, and every text recorded instead of sent."""
    monkeypatch.setattr(settings, "webhook_url", "https://api.example.com")
    monkeypatch.setattr(settings, "twilio_account_sid", "AC_test")
    monkeypatch.setattr(settings, "twilio_auth_token", "token")
    monkeypatch.setattr(settings, "live_transfer_bridge_number", _BRIDGE)
    texts: list[tuple[str, str]] = []

    async def _sms(db, to: str, body: str, media_url: str | None = None) -> SmsResult:  # noqa: ANN001
        texts.append((to, body))
        return SmsResult(ok=True, status="sent", sid=f"SM_{len(texts)}")

    for module in (
        "app.services.owner_notifications",
        "app.api.v1.transfer",
        "app.agents.tools.messaging",
    ):
        monkeypatch.setattr(f"{module}.send_sms", _sms)
    return texts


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


def _business(mode: str = "always", person: str = "off") -> Business:
    """Mike's HVAC with live transfer `mode` for emergencies and `person` for "wants a person"."""
    return Business(
        id=BIZ_ID,
        name="Mike's HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
        business_phone="+14255550000",
        settings_json={
            "live_transfer": mode,
            "live_transfer_person": person,
            "vapi_phone_number": _AI_LINE,
        },
    )


async def _setup(
    db: AsyncSession, mode: str = "always", person: str = "off"
) -> tuple[Business, Conversation]:
    """Tom, Sara, Raj take live calls (in that order); Tom and Sara said YES to texts, Raj didn't; Ann doesn't take calls."""
    business = _business(mode, person)
    conv = Conversation(business_id=BIZ_ID, channel="phone", status="open")
    db.add_all(
        [
            business,
            conv,
            AlertRecipient(
                business_id=BIZ_ID,
                position=0,
                name="Tom",
                phone=_TOM,
                takes_live_calls=True,
                sms_consent="granted",
            ),
            AlertRecipient(
                business_id=BIZ_ID,
                position=1,
                name="Sara",
                phone=_SARA,
                takes_live_calls=True,
                sms_consent="granted",
            ),
            AlertRecipient(
                business_id=BIZ_ID,
                position=2,
                name="Raj",
                phone=_RAJ,
                takes_live_calls=True,
                sms_consent="pending",
            ),
            AlertRecipient(
                business_id=BIZ_ID,
                position=3,
                name="Ann",
                phone=_ANN,
                takes_live_calls=False,
                sms_consent="granted",
            ),
        ]
    )
    await db.commit()
    return business, conv


# ── When, and who ────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("mode", "person", "trigger", "open_now", "expected"),
    [
        pytest.param("off", "after_hours", "emergency", False, False, id="emergency-off"),
        pytest.param("always", "off", "emergency", True, True, id="emergency-any-time-in-hours"),
        pytest.param(
            "after_hours", "off", "emergency", True, False, id="emergency-after-hours-open"
        ),
        pytest.param(
            "after_hours", "off", "emergency", False, True, id="emergency-after-hours-closed"
        ),
        pytest.param("always", "off", "customer_requested", False, False, id="person-off"),
        pytest.param(
            "always", "after_hours", "customer_requested", True, False, id="person-in-hours"
        ),
        pytest.param(
            "off", "after_hours", "customer_requested", False, True, id="person-after-hours"
        ),
    ],
)
async def test_transfer_allowed_now(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    person: str,
    trigger: str,
    open_now: bool,
    expected: bool,
) -> None:
    """Emergencies follow the emergency setting, "wants a person" its own; after-hours only while closed."""
    monkeypatch.setattr(business_hours, "is_open", lambda *_: open_now)
    assert transfer_allowed_now(_business(mode, person), trigger) is expected


async def test_people_to_ring_are_the_live_call_takers_in_order(db: AsyncSession) -> None:
    """Tom, Sara, Raj (not Ann, who doesn't take calls), in list order."""
    business, _ = await _setup(db)
    assert [p.name for p in await people_to_ring(db, business)] == ["Tom", "Sara", "Raj"]


async def test_people_to_ring_skip_business_lines_and_stop_at_three(db: AsyncSession) -> None:
    """A business line on the list is never rung (transfer loop), and at most three people are."""
    business, _ = await _setup(db)
    db.add_all(
        [
            AlertRecipient(
                business_id=BIZ_ID,
                position=4,
                name="Front desk",
                phone="+14255550000",
                takes_live_calls=True,
            ),
            AlertRecipient(
                business_id=BIZ_ID,
                position=5,
                name="Fourth",
                phone="+12065550009",
                takes_live_calls=True,
            ),
        ]
    )
    await db.commit()

    people = await people_to_ring(db, business)

    assert [p.name for p in people] == ["Tom", "Sara", "Raj"]


# ── The tool ─────────────────────────────────────────────────────


def _agent_context(
    db: AsyncSession,
    conv: Conversation,
    *,
    source: str = "vapi_inbound",
    control_url: str | None = _CONTROL,
    caller: str | None = _CALLER,
) -> list[tuple]:
    """The context variables a Vapi tool call sets, as (variable, value) pairs."""
    return [
        (db_session, db),
        (current_business_id, str(BIZ_ID)),
        (current_conversation_id, str(conv.id)),
        (current_source, source),
        (current_control_url, control_url),
        (current_caller_number, caller),
    ]


async def _invoke(tool, args: dict, context: list[tuple]) -> str:  # noqa: ANN001
    tokens = [var.set(value) for var, value in context]
    try:
        return await tool.ainvoke(args)
    finally:
        for (var, _), token in zip(context, tokens, strict=True):
            var.reset(token)


async def _tool(
    db: AsyncSession,
    conv: Conversation,
    *,
    name: str = "Jane Doe",
    phone: str = "",
    trigger: str = "emergency",
    **context: object,
) -> str:
    args = {
        "reason": "burst pipe",
        "trigger": trigger,
        "customer_name": name,
        "customer_phone": phone,
    }
    return await _invoke(transfer_to_team, args, _agent_context(db, conv, **context))


@pytest.fixture
def handovers(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Record Vapi transfer requests (control url, bridge number) instead of making them; they succeed."""
    calls: list[tuple[str, str]] = []

    async def _hand_over(control_url: str, bridge: str) -> bool:
        calls.append((control_url, bridge))
        return True

    monkeypatch.setattr("app.agents.tools.transfer.hand_call_to_bridge", _hand_over)
    return calls


@pytest.mark.parametrize(
    ("setup", "kwargs"),
    [
        pytest.param("always", {"source": "web_chat"}, id="web-chat"),
        pytest.param("off", {}, id="setting-off"),
        pytest.param("always", {"control_url": None}, id="no-vapi-control-url"),
        pytest.param("nobody", {}, id="nobody-takes-live-calls"),
        pytest.param("no-bridge", {}, id="no-bridge-number-set-up"),
        pytest.param(
            "always", {"trigger": "customer_requested"}, id="asks-for-a-person-but-that-is-off"
        ),
    ],
)
async def test_tool_falls_back_to_handoff_when_a_transfer_cannot_happen(
    db: AsyncSession,
    handovers: list,
    monkeypatch: pytest.MonkeyPatch,
    setup: str,
    kwargs: dict,
) -> None:
    """In each case the AI is told to use handoff_to_human; nothing is handed over or flagged."""
    business, conv = await _setup(db, "off" if setup == "off" else "always")
    if setup == "nobody":
        for person in await people_to_ring(db, business):
            person.takes_live_calls = False
        await db.commit()
    if setup == "no-bridge":
        monkeypatch.setattr(settings, "live_transfer_bridge_number", None)

    result = await _tool(db, conv, **kwargs)

    assert "Call handoff_to_human instead" in result
    assert handovers == []
    assert conv.escalation_status is None


async def test_tool_flags_the_escalation_quietly_and_has_vapi_hand_over(
    db: AsyncSession, handovers: list, _env: list
) -> None:
    """Emergency: Needs Human (no alert texts yet), who to ring and the caller's number saved, Vapi asked to transfer to the bridge."""
    _, conv = await _setup(db)

    result = await _tool(db, conv)

    assert "being put through to the team" in result
    assert handovers == [(_CONTROL, _BRIDGE)]
    await db.refresh(conv)
    assert (conv.escalation_status, conv.escalation_trigger) == ("needs_review", "emergency")
    state = conv.state_json[TRANSFER_KEY]
    assert [p["name"] for p in state["people"]] == ["Tom", "Sara", "Raj"]
    assert (state["status"], state["reason"], state["caller_number"]) == (
        "handing_over",
        "burst pipe",
        _CALLER,
    )
    customer = await db.get(Customer, conv.customer_id)
    assert (customer.name, customer.phone) == ("Jane Doe", _CALLER)
    assert _env == []  # nobody texted yet: their phones are about to ring
    check = await db.scalar(select(ScheduledTask).where(ScheduledTask.kind == HANDOVER_CHECK_KIND))
    assert check is not None and check.payload == {"conversation_id": str(conv.id)}
    started = datetime.fromisoformat(state["started_at"]).replace(tzinfo=None)
    assert abs((check.run_at.replace(tzinfo=None) - started).total_seconds() - HANDOVER_SECONDS) < 5


@pytest.mark.parametrize(
    ("status", "alerted"),
    [
        pytest.param("handing_over", True, id="caller-never-reached-the-bridge"),
        pytest.param("ringing", False, id="bridge-reached"),
    ],
)
async def test_handover_check_alerts_everyone_if_the_caller_never_arrived(
    db: AsyncSession,
    engine,  # noqa: ANN001
    monkeypatch: pytest.MonkeyPatch,
    handovers: list,
    _env: list,
    status: str,
    alerted: bool,
) -> None:
    """Two minutes on, still handing over (hung up mid-handover, or unmatched): urgent alert to everyone; otherwise nothing."""
    monkeypatch.setattr(
        escalation_jobs, "AsyncSessionLocal", async_sessionmaker(engine, expire_on_commit=False)
    )
    _, conv = await _setup(db)
    await _tool(db, conv)
    await db.refresh(conv)
    conv.state_json = {
        **conv.state_json,
        TRANSFER_KEY: {**conv.state_json[TRANSFER_KEY], "status": status},
    }
    await db.commit()

    outcome = await escalation_jobs.check_handover(
        DueTask(uuid.uuid4(), BIZ_ID, datetime.now(UTC), {"conversation_id": str(conv.id)})
    )

    assert (outcome.status == "done") is alerted
    assert ({to for to, _ in _env} == {_TOM, _SARA, _ANN}) is alerted
    assert (_env == []) is not alerted
    await db.refresh(conv)
    expected = "handover_failed" if alerted else status
    assert conv.state_json[TRANSFER_KEY]["status"] == expected


async def test_tool_alerts_everyone_if_vapi_will_not_hand_over(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, _env: list
) -> None:
    """Vapi refuses the transfer: the caller stays with the AI, which says the team got an urgent alert."""

    async def _refused(control_url: str, bridge: str) -> bool:
        return False

    monkeypatch.setattr("app.agents.tools.transfer.hand_call_to_bridge", _refused)
    _, conv = await _setup(db)

    result = await _tool(db, conv)

    assert "sent an urgent alert to the team" in result
    assert {to for to, _ in _env} == {_TOM, _SARA, _ANN}  # everyone who said YES
    assert all(
        body.startswith("Mike's HVAC: URGENT - Jane Doe has an emergency") for _, body in _env
    )
    await db.refresh(conv)
    assert conv.state_json[TRANSFER_KEY]["status"] == "handover_failed"


@pytest.mark.parametrize(
    ("name", "caller", "missing"),
    [
        pytest.param("unknown", _CALLER, "name", id="placeholder-name"),
        pytest.param("", _CALLER, "name", id="no-name"),
        pytest.param("Jane Doe", None, "callback number", id="no-number-and-caller-id-blocked"),
        pytest.param("", None, "name and callback number", id="neither"),
    ],
)
async def test_tool_sends_the_ai_back_once_for_missing_details(
    db: AsyncSession, handovers: list, name: str, caller: str | None, missing: str
) -> None:
    """Regression (real call, 2026-11-18: name "unknown"): the first try asks for what's missing; the second goes through regardless."""
    _, conv = await _setup(db)

    first = await _tool(db, conv, name=name, caller=caller)
    second = await _tool(db, conv, name=name, caller=caller)

    assert f"ask the caller for their {missing}" in first
    assert "being put through to the team" in second
    assert len(handovers) == 1


async def test_tool_refuses_a_second_transfer_while_one_is_running(
    db: AsyncSession, handovers: list
) -> None:
    """Called twice: the second call does nothing and tells the AI to just hold."""
    _, conv = await _setup(db)
    await _tool(db, conv)

    result = await _tool(db, conv)

    assert "already being put through" in result
    assert len(handovers) == 1


async def _handoff(db: AsyncSession, conv: Conversation) -> str:
    args = {"reason": "gas smell", "trigger": "emergency", "customer_name": "Jane Doe"}
    return await _invoke(handoff_to_human, args, _agent_context(db, conv))


@pytest.mark.parametrize(
    ("status", "blocked"),
    [
        pytest.param("handing_over", True, id="handing-over"),
        pytest.param("ringing", True, id="ringing"),
        pytest.param("connected", True, id="connected"),
        pytest.param("handover_failed", False, id="handover-failed"),
    ],
)
async def test_handoff_to_human_is_refused_while_a_transfer_runs(
    db: AsyncSession, handovers: list, _env: list, status: str, blocked: bool
) -> None:
    """Regression (real call, 2026-11-18: both tools in one turn): no second alert while the team's phones ring; after a failed handover it works as usual."""
    _, conv = await _setup(db)
    await _tool(db, conv)
    await db.refresh(conv)
    conv.state_json = {
        **conv.state_json,
        TRANSFER_KEY: {**conv.state_json[TRANSFER_KEY], "status": status},
    }
    conv.escalation_status = None  # so a handoff that does run is a fresh one
    await db.commit()

    result = await _handoff(db, conv)

    assert ("already being put through to the team live" in result) is blocked
    assert (conv.escalation_status is None) is blocked


# ── The call script ──────────────────────────────────────────────


async def _bridge_call(client: AsyncClient, from_number: str = _CALLER):  # noqa: ANN202
    """Twilio's request when Vapi's transfer reaches the bridge number."""
    return await client.post(
        "/api/v1/transfer/inbound", data={"From": from_number, "To": _BRIDGE, "CallSid": "CA_b"}
    )


async def _started(
    db: AsyncSession, client: AsyncClient, handovers: list
) -> tuple[Conversation, str]:
    """Run the tool, then the bridge leg's first request; returns the conversation and its TwiML."""
    _, conv = await _setup(db)
    await _tool(db, conv)
    response = await _bridge_call(client)
    assert response.status_code == 200
    return conv, response.text


async def _ringing(client: AsyncClient, conv: Conversation, step: int):  # noqa: ANN202
    """Twilio's status callback: person `step`'s phone is ringing."""
    return await client.post(
        f"/api/v1/transfer/{conv.id}/ringing?step={step}", data={"CallStatus": "ringing"}
    )


async def test_bridge_call_says_we_are_connecting_and_rings_the_first_person(
    db: AsyncSession, client: AsyncClient, handovers: list, _env: list
) -> None:
    """The caller hears "Connecting you…"; Tom rings for 15s from the business's Avansa line, screened; no text until his phone rings."""
    conv, twiml = await _started(db, client, handovers)

    assert twiml.startswith("<Response><Say>Connecting you to the on-call team now.")
    assert f'<Dial timeout="{RING_SECONDS}" callerId="{_AI_LINE}"' in twiml
    assert f'action="https://api.example.com/api/v1/transfer/{conv.id}/after?step=0"' in twiml
    assert f'url="https://api.example.com/api/v1/transfer/{conv.id}/screen?step=0"' in twiml
    assert (
        f'statusCallback="https://api.example.com/api/v1/transfer/{conv.id}/ringing?step=0" '
        'statusCallbackEvent="ringing"'
    ) in twiml
    assert f">{_TOM}</Number>" in twiml
    assert _env == []
    await db.refresh(conv)
    state = conv.state_json[TRANSFER_KEY]
    assert state["status"] == "ringing"
    assert [(a["name"], a["outcome"]) for a in state["attempts"]] == [("Tom", "ringing")]


async def test_bridge_call_from_the_business_line_also_matches(
    db: AsyncSession, client: AsyncClient, handovers: list
) -> None:
    """If Vapi shows the business's Avansa line as caller ID instead of the caller's, the transfer is still found."""
    _, conv = await _setup(db)
    await _tool(db, conv)

    response = await _bridge_call(client, _AI_LINE)

    assert f">{_TOM}</Number>" in response.text


@pytest.mark.parametrize(
    "case",
    [
        pytest.param("stranger", id="unknown-caller"),
        pytest.param("stale", id="transfer-older-than-the-window"),
        pytest.param("already-ringing", id="second-bridge-call"),
    ],
)
async def test_a_bridge_call_with_no_handover_ends_politely(
    db: AsyncSession, client: AsyncClient, handovers: list, case: str
) -> None:
    """No transfer handing over for this caller: nothing is rung; the call ends with an apology."""
    _, conv = await _setup(db)
    await _tool(db, conv)
    if case == "stale":
        await db.refresh(conv)
        state = conv.state_json[TRANSFER_KEY]
        old = datetime.now(UTC) - timedelta(seconds=HANDOVER_SECONDS + 5)
        conv.state_json = {
            **conv.state_json,
            TRANSFER_KEY: {**state, "started_at": old.isoformat()},
        }
        await db.commit()
    if case == "already-ringing":
        await _bridge_call(client)

    response = await _bridge_call(client, "+19995550000" if case == "stranger" else _CALLER)

    assert response.text == (
        "<Response><Say>Sorry, this call couldn't be connected. Please call the business "
        "back. Goodbye.</Say><Hangup/></Response>"
    )


async def test_ringing_texts_the_heads_up_once(
    db: AsyncSession, client: AsyncClient, handovers: list, _env: list
) -> None:
    """Regression (real call, 2026-11-18: text for a ring that never came, "1" texted back): only a ringing phone gets it, once, naming the number to answer."""
    conv, _ = await _started(db, client, handovers)

    first = await _ringing(client, conv, 0)
    await _ringing(client, conv, 0)

    assert first.status_code == 204
    assert _env == [
        (
            _TOM,
            "Mike's HVAC: incoming Avansa transfer from Jane Doe - burst pipe. "
            "Answer the call from (425) 555-7777 and press 1 on the call.",
        )
    ]


async def test_screening_tells_them_who_and_asks_for_1(
    db: AsyncSession, client: AsyncClient, handovers: list
) -> None:
    """Whoever picks up hears the business, the caller, the emergency and the reason, and must press 1."""
    conv, _ = await _started(db, client, handovers)

    twiml = (await client.post(f"/api/v1/transfer/{conv.id}/screen?step=0", data={})).text

    assert '<Gather numDigits="1"' in twiml
    assert (
        "Avansa call for Mike&apos;s HVAC. Jane Doe has an emergency: burst pipe. Press 1 to take the call."
        in twiml.replace("'", "&apos;")
    )
    assert twiml.endswith("<Hangup/></Response>")


async def test_pressing_1_connects_and_marks_who_took_it(
    db: AsyncSession, client: AsyncClient, handovers: list
) -> None:
    """Tom presses 1: an empty response connects the call; the transfer and the escalation say Tom has it."""
    conv, _ = await _started(db, client, handovers)

    response = await client.post(
        f"/api/v1/transfer/{conv.id}/screen-result?step=0", data={"Digits": "1"}
    )

    assert response.text == "<Response></Response>"
    await db.refresh(conv)
    state = conv.state_json[TRANSFER_KEY]
    assert (state["status"], state["connected_to"], state["attempts"][0]["outcome"]) == (
        "connected",
        "Tom",
        "accepted",
    )
    assert conv.escalation_claimed_by == "Tom"


@pytest.mark.parametrize("digits", ["2", ""])
async def test_any_other_key_hangs_up_their_leg(
    db: AsyncSession, client: AsyncClient, handovers: list, digits: str
) -> None:
    """Pressing another key (or nothing): their leg hangs up, recorded as declined, so the next person rings."""
    conv, _ = await _started(db, client, handovers)

    response = await client.post(
        f"/api/v1/transfer/{conv.id}/screen-result?step=0", data={"Digits": digits}
    )

    assert response.text == "<Response><Hangup/></Response>"
    await db.refresh(conv)
    assert conv.state_json[TRANSFER_KEY]["attempts"][0]["outcome"] == "declined"


async def test_after_a_connected_call_the_caller_leg_hangs_up(
    db: AsyncSession, client: AsyncClient, handovers: list
) -> None:
    """Tom took it and they finished talking: the call ends; nobody else rings."""
    conv, _ = await _started(db, client, handovers)
    await client.post(f"/api/v1/transfer/{conv.id}/screen-result?step=0", data={"Digits": "1"})

    response = await client.post(
        f"/api/v1/transfer/{conv.id}/after?step=0",
        data={"DialCallStatus": "completed", "To": _BRIDGE},
    )

    assert response.text == "<Response><Hangup/></Response>"


async def test_no_answer_rings_the_next_person_from_the_business_line(
    db: AsyncSession, client: AsyncClient, handovers: list, _env: list
) -> None:
    """Tom didn't answer: recorded as no_answer; Sara rings next, still from the Avansa line (not the bridge), and her text comes when her phone rings."""
    conv, _ = await _started(db, client, handovers)

    twiml = (
        await client.post(
            f"/api/v1/transfer/{conv.id}/after?step=0",
            data={"DialCallStatus": "no-answer", "To": _BRIDGE},
        )
    ).text
    await _ringing(client, conv, 1)

    assert f">{_SARA}</Number>" in twiml and "after?step=1" in twiml
    assert f'callerId="{_AI_LINE}"' in twiml
    assert [to for to, _ in _env] == [_SARA]
    await db.refresh(conv)
    assert [(a["name"], a["outcome"]) for a in conv.state_json[TRANSFER_KEY]["attempts"]] == [
        ("Tom", "no_answer"),
        ("Sara", "ringing"),
    ]


async def test_raj_gets_no_heads_up_text_without_consent(
    db: AsyncSession, client: AsyncClient, handovers: list, _env: list
) -> None:
    """Raj never replied YES, so his phone rings but he gets no text."""
    conv, _ = await _started(db, client, handovers)
    for step in (0, 1):
        await client.post(
            f"/api/v1/transfer/{conv.id}/after?step={step}",
            data={"DialCallStatus": "no-answer", "To": _BRIDGE},
        )

    response = await _ringing(client, conv, 2)

    assert response.status_code == 204
    assert _env == []


async def test_when_nobody_answers_the_caller_is_told_and_everyone_is_alerted(
    db: AsyncSession, client: AsyncClient, handovers: list, _env: list
) -> None:
    """All three rang out: the caller hears the fallback; everyone who said YES gets the urgent alert with a claim link."""
    conv, _ = await _started(db, client, handovers)
    for step in (0, 1):
        await client.post(
            f"/api/v1/transfer/{conv.id}/after?step={step}",
            data={"DialCallStatus": "no-answer", "To": _BRIDGE},
        )

    twiml = (
        await client.post(
            f"/api/v1/transfer/{conv.id}/after?step=2",
            data={"DialCallStatus": "no-answer", "To": _BRIDGE},
        )
    ).text

    assert "I couldn&apos;t reach anyone on the team right now" in twiml.replace("'", "&apos;")
    assert twiml.endswith("<Hangup/></Response>")
    assert {to for to, _ in _env} == {_TOM, _SARA, _ANN}
    assert all("URGENT" in body and "Take it: " in body for _, body in _env)
    await db.refresh(conv)
    assert conv.state_json[TRANSFER_KEY]["status"] == "nobody_answered"


async def test_a_conversation_without_a_transfer_is_404(
    db: AsyncSession, client: AsyncClient
) -> None:
    """A ringing callback for a conversation with no transfer: 404."""
    _, conv = await _setup(db)
    assert (await _ringing(client, conv, 0)).status_code == 404


async def test_a_request_without_twilios_signature_is_401(
    db: AsyncSession, client: AsyncClient, handovers: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Outside dev, the call script only answers Twilio: a missing signature is a 401."""
    _, conv = await _setup(db)
    await _tool(db, conv)
    monkeypatch.setattr(settings, "env", "prod")

    response = await _bridge_call(client)

    assert response.status_code == 401


@pytest.mark.parametrize(
    ("sender", "expected"),
    [
        pytest.param(_TOM, "Texting 1 doesn't connect you.", id="team-member"),
        pytest.param("+19995550000", None, id="anyone-else"),
    ],
)
async def test_texting_1_back_gets_guidance(
    db: AsyncSession, client: AsyncClient, sender: str, expected: str | None
) -> None:
    """Regression (real call, 2026-11-18): a team member who texts "1" is told to press 1 on the call; anyone else gets no reply."""
    await _setup(db)

    response = await client.post(
        "/api/v1/sms/inbound", data={"From": sender, "To": _AI_LINE, "Body": " 1 "}
    )

    if expected is None:
        assert response.text == "<Response></Response>"
    else:
        assert expected in response.text


# ── The setting, and where the tool is offered ───────────────────


@pytest.fixture
def deploys(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    async def _deploy(self, business_id: str, db) -> None:  # noqa: ANN001
        calls.append(business_id)

    monkeypatch.setattr(AgentConfigService, "deploy_to_vapi", _deploy)
    return calls


async def test_setting_starts_off_and_counts_who_would_be_rung(
    db: AsyncSession, client: AsyncClient
) -> None:
    business = _business("off")
    business.settings_json = {}
    db.add_all(
        [
            business,
            AlertRecipient(business_id=BIZ_ID, name="Tom", phone=_TOM, takes_live_calls=True),
        ]
    )
    await db.commit()

    assert (await client.get("/api/v1/alerts/live-transfer")).json() == {
        "mode": "off",
        "person_mode": "off",
        "people": 1,
    }


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param({"mode": "always"}, ("always", "after_hours"), id="person-left-out-keeps-it"),
        pytest.param(
            {"mode": "after_hours", "person_mode": "off"}, ("after_hours", "off"), id="both-set"
        ),
        pytest.param({"mode": "off", "person_mode": "off"}, ("off", "off"), id="both-off"),
    ],
)
async def test_changing_the_setting_saves_and_redeploys_the_phone_assistant(
    db: AsyncSession, client: AsyncClient, deploys: list, body: dict, expected: tuple
) -> None:
    """Saving stores both settings (a person_mode left out stays as it was) and pushes the new tools and prompt to Vapi."""
    business, _ = await _setup(db, "off", "after_hours")
    business.settings_json = {**business.settings_json, "vapi_assistant_id": "asst_1"}
    await db.commit()

    response = await client.put("/api/v1/alerts/live-transfer", json=body)

    assert response.json() == {"mode": expected[0], "person_mode": expected[1], "people": 3}
    await db.refresh(business)
    assert (
        business.settings_json["live_transfer"],
        business.settings_json["live_transfer_person"],
    ) == expected
    assert deploys == [str(BIZ_ID)]


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"mode": "always"}, id="emergencies-on"),
        pytest.param({"mode": "off", "person_mode": "after_hours"}, id="person-on"),
    ],
)
async def test_turning_either_on_with_nobody_to_ring_is_refused(
    db: AsyncSession, client: AsyncClient, deploys: list, body: dict
) -> None:
    """Either setting on, with nobody who takes live calls: 422, nothing saved."""
    db.add(_business("off"))
    await db.commit()

    response = await client.put("/api/v1/alerts/live-transfer", json=body)

    assert response.status_code == 422
    assert "Nobody on the alert list takes live calls" in response.json()["detail"]


async def test_wants_a_person_cannot_ring_any_time(
    db: AsyncSession, client: AsyncClient, deploys: list
) -> None:
    """There's no "always" for requests for a person (decided 2026-11-19): the API rejects it."""
    await _setup(db, "off")

    response = await client.put(
        "/api/v1/alerts/live-transfer", json={"mode": "off", "person_mode": "always"}
    )

    assert response.status_code == 422
    assert deploys == []


@pytest.mark.parametrize(
    ("mode", "person", "offered", "emergency_step", "tool_line"),
    [
        pytest.param("off", "off", False, False, None, id="both-off"),
        pytest.param(
            "always",
            "off",
            True,
            True,
            "When the caller confirmed an emergency, put them through live",
            id="emergencies-only",
        ),
        pytest.param(
            "off",
            "after_hours",
            True,
            False,
            "When the caller asks to speak to a person, put them through live",
            id="person-only",
        ),
        pytest.param(
            "after_hours",
            "after_hours",
            True,
            True,
            "When the caller confirmed an emergency, or asks to speak to a person, put them",
            id="both-on",
        ),
    ],
)
async def test_the_tool_and_its_guidance_follow_each_setting(
    db: AsyncSession,
    mode: str,
    person: str,
    offered: bool,
    emergency_step: bool,
    tool_line: str | None,
) -> None:
    """Vapi gets transfer_to_team when either setting is on; the prompt names only the cases that are on (emergency step 4 only with emergencies on); web chat never does."""
    await _setup(db, mode, person)
    db.add(
        Agent(
            business_id=BIZ_ID,
            type="concierge",
            tone="warm",
            use_knowledge=False,
            voice_agent_enabled=True,
        )
    )
    await db.commit()
    service = AgentConfigService()

    assistant = await service.render_vapi_assistant(str(BIZ_ID), db)
    chat_prompt = await service.render_system_prompt(str(BIZ_ID), db)
    prompt = assistant["model"]["messages"][0]["content"]

    tool_names = [
        t["function"]["name"] for t in assistant["model"]["tools"] if t.get("type") == "function"
    ]
    assert ("transfer_to_team" in tool_names) is offered
    assert ("4. Then call transfer_to_team" in prompt) is emergency_step
    if tool_line:
        assert tool_line in prompt
    assert "transfer_to_team" not in chat_prompt


async def test_ring_limits_stay_within_the_promise_to_the_caller() -> None:
    """At most three people, each rung under carrier no-answer forwarding (~20s): "a minute or two", no loops."""
    assert live_transfer.MAX_PEOPLE == 3
    assert live_transfer.RING_SECONDS < 20


@pytest.mark.parametrize(
    ("mode", "expected_step_4"),
    [
        pytest.param(
            "off",
            '4. Then call handoff_to_human with trigger "emergency" and a reason that says what is '
            "happening, in a few words. If you're saving the job with create_lead in the same "
            'conversation, set urgency "emergency" there instead',
            id="off",
        ),
        pytest.param(
            "always",
            'If you\'re also saving the job with create_lead, leave its urgency "normal"',
            id="on",
        ),
    ],
)
async def test_emergency_step_4_is_one_complete_line(
    db: AsyncSession, mode: str, expected_step_4: str
) -> None:
    """Regression: the live-transfer branch once split step 4 so its second sentence started a new line.

    With transfer on, an emergency lead would text everyone while their phones
    ring, so the prompt says to leave the lead's urgency "normal".
    """
    await _setup(db, mode)
    db.add(
        Agent(
            business_id=BIZ_ID,
            type="concierge",
            tone="warm",
            use_knowledge=False,
            voice_agent_enabled=True,
        )
    )
    await db.commit()

    prompt = (await AgentConfigService().render_vapi_assistant(str(BIZ_ID), db))["model"][
        "messages"
    ][0]["content"]
    step_4 = next(line for line in prompt.splitlines() if line.startswith("4. Then call"))

    assert expected_step_4 in step_4
    assert "\n If you're" not in prompt
