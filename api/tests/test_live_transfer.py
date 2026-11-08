"""Tests for live transfer (docs/plans/escalation.md, Phase 3).

The AI's transfer_to_team tool hands a phone call to our Twilio call script,
which rings the team one at a time with call screening, then falls back to
an urgent alert. Twilio's REST API, texts and the Vapi redeploy are all
stubbed; nothing leaves the process.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.config import AgentConfigService
from app.agents.context import (
    current_business_id,
    current_call_sid,
    current_caller_number,
    current_conversation_id,
    current_source,
    db_session,
)
from app.agents.tools.transfer import transfer_to_team
from app.core.config import settings
from app.core.database import get_db
from app.main import app
from app.models import Agent, AlertRecipient, Business, Conversation
from app.services import business_hours, live_transfer
from app.services.live_transfer import (
    RING_SECONDS,
    TRANSFER_KEY,
    people_to_ring,
    transfer_allowed_now,
)
from app.services.sms import SmsResult

pytestmark = pytest.mark.asyncio

# The dev-auth fallback signs in as the owner of this business (app/core/auth.py).
BIZ_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")
_AI_LINE = "+14255557777"  # the business's Avansa number (Twilio "To" on the caller's leg)
_TOM, _SARA, _RAJ, _ANN = "+12065550002", "+12065550003", "+12065550004", "+12065550005"


@pytest.fixture(autouse=True)
def _schema_before_any_model(engine) -> None:  # noqa: ANN001
    """Create the schema before any model is built (see BACKLOG, "SQLite type swap is order-dependent")."""


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """A public webhook URL, Twilio creds, and every text recorded instead of sent."""
    monkeypatch.setattr(settings, "webhook_url", "https://api.example.com")
    monkeypatch.setattr(settings, "twilio_account_sid", "AC_test")
    monkeypatch.setattr(settings, "twilio_auth_token", "token")
    texts: list[tuple[str, str]] = []

    async def _sms(db, to: str, body: str, media_url: str | None = None) -> SmsResult:  # noqa: ANN001
        texts.append((to, body))
        return SmsResult(ok=True, status="sent", sid=f"SM_{len(texts)}")

    for module in ("app.services.owner_notifications", "app.api.v1.transfer"):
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


def _business(mode: str = "always") -> Business:
    return Business(
        id=BIZ_ID,
        name="Mike's HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
        business_phone="+14255550000",
        settings_json={"live_transfer": mode, "vapi_phone_number": _AI_LINE},
    )


async def _setup(db: AsyncSession, mode: str = "always") -> tuple[Business, Conversation]:
    """Tom, Sara, Raj take live calls (in that order); Tom and Sara said YES to texts, Raj didn't; Ann doesn't take calls."""
    business = _business(mode)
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
    ("mode", "open_now", "expected"),
    [
        pytest.param("off", False, False, id="off"),
        pytest.param("always", True, True, id="always-even-in-hours"),
        pytest.param("after_hours", True, False, id="after-hours-but-open"),
        pytest.param("after_hours", False, True, id="after-hours-and-closed"),
    ],
)
async def test_transfer_allowed_now(
    monkeypatch: pytest.MonkeyPatch, mode: str, open_now: bool, expected: bool
) -> None:
    """Off never; always always; after-hours only while the business is closed."""
    monkeypatch.setattr(business_hours, "is_open", lambda *_: open_now)
    assert transfer_allowed_now(_business(mode)) is expected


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


async def _tool(
    db: AsyncSession,
    conv: Conversation,
    *,
    source: str = "vapi_inbound",
    call_sid: str | None = "CA_live",
    caller: str | None = "+12065550100",
    trigger: str = "emergency",
) -> str:
    values = [
        (db_session, db),
        (current_business_id, str(BIZ_ID)),
        (current_conversation_id, str(conv.id)),
        (current_source, source),
        (current_call_sid, call_sid),
        (current_caller_number, caller),
    ]
    tokens = [var.set(value) for var, value in values]
    try:
        return await transfer_to_team.ainvoke(
            {"reason": "burst pipe", "trigger": trigger, "customer_name": "Jane Doe"}
        )
    finally:
        for (var, _), token in zip(values, tokens, strict=True):
            var.reset(token)


@pytest.fixture
def redirects(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Record Twilio call redirects (call sid, url) instead of making them; they succeed."""
    calls: list[tuple[str, str]] = []

    async def _redirect(call_sid: str, url: str) -> bool:
        calls.append((call_sid, url))
        return True

    monkeypatch.setattr("app.agents.tools.transfer.redirect_call", _redirect)
    return calls


@pytest.mark.parametrize(
    ("setup", "kwargs"),
    [
        pytest.param("always", {"source": "web_chat"}, id="web-chat"),
        pytest.param("off", {}, id="setting-off"),
        pytest.param("always", {"call_sid": None}, id="no-twilio-call-id"),
        pytest.param("nobody", {}, id="nobody-takes-live-calls"),
    ],
)
async def test_tool_falls_back_to_handoff_when_a_transfer_cannot_happen(
    db: AsyncSession, redirects: list, setup: str, kwargs: dict
) -> None:
    """In each case the AI is told to use handoff_to_human; nothing is redirected or flagged."""
    business, conv = await _setup(db, "off" if setup == "off" else "always")
    if setup == "nobody":
        for person in await people_to_ring(db, business):
            person.takes_live_calls = False
        await db.commit()

    result = await _tool(db, conv, **kwargs)

    assert "Call handoff_to_human instead" in result
    assert redirects == []
    assert conv.escalation_status is None


async def test_tool_flags_the_escalation_quietly_and_hands_the_call_over(
    db: AsyncSession, redirects: list, _env: list
) -> None:
    """Emergency: Needs Human (no alert texts yet), the people to ring recorded, the caller linked, the call redirected."""
    _, conv = await _setup(db)

    result = await _tool(db, conv)

    assert "being put through to the team" in result
    assert redirects == [("CA_live", f"https://api.example.com/api/v1/transfer/{conv.id}/start")]
    await db.refresh(conv)
    assert (conv.escalation_status, conv.escalation_trigger) == ("needs_review", "emergency")
    state = conv.state_json[TRANSFER_KEY]
    assert [p["name"] for p in state["people"]] == ["Tom", "Sara", "Raj"]
    assert (state["status"], state["reason"]) == ("ringing", "burst pipe")
    assert conv.customer_id is not None
    assert _env == []  # nobody texted yet: their phones are about to ring


async def test_tool_alerts_everyone_if_the_call_cannot_be_handed_over(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, _env: list
) -> None:
    """Twilio refuses the redirect: the caller stays with the AI, which says the team got an urgent alert."""

    async def _refused(call_sid: str, url: str) -> bool:
        return False

    monkeypatch.setattr("app.agents.tools.transfer.redirect_call", _refused)
    _, conv = await _setup(db)

    result = await _tool(db, conv)

    assert "sent an urgent alert to the team" in result
    assert {to for to, _ in _env} == {_TOM, _SARA, _ANN}  # everyone who said YES
    assert all(
        body.startswith("Mike's HVAC: URGENT - Jane Doe has an emergency") for _, body in _env
    )


# ── The call script ──────────────────────────────────────────────


async def _started(
    db: AsyncSession, client: AsyncClient, redirects: list
) -> tuple[Conversation, str]:
    """Run the tool, then Twilio's first request; returns the conversation and the start TwiML."""
    _, conv = await _setup(db)
    await _tool(db, conv)
    response = await client.post(
        f"/api/v1/transfer/{conv.id}/start", data={"To": _AI_LINE, "From": "+12065550100"}
    )
    assert response.status_code == 200
    return conv, response.text


async def test_start_says_we_are_connecting_and_rings_the_first_person(
    db: AsyncSession, client: AsyncClient, redirects: list, _env: list
) -> None:
    """The caller hears "Connecting you…"; Tom rings for 15s from the business line, screened; Tom gets a heads-up text."""
    conv, twiml = await _started(db, client, redirects)

    assert twiml.startswith("<Response><Say>Connecting you to the on-call team now.")
    assert f'<Dial timeout="{RING_SECONDS}" callerId="{_AI_LINE}"' in twiml
    assert f'action="https://api.example.com/api/v1/transfer/{conv.id}/after?step=0"' in twiml
    assert f'url="https://api.example.com/api/v1/transfer/{conv.id}/screen?step=0"' in twiml
    assert f">{_TOM}</Number>" in twiml
    assert _env == [
        (
            _TOM,
            "Mike's HVAC: incoming Avansa transfer from Jane Doe - burst pipe. Pick up and press 1 to take it.",
        )
    ]
    await db.refresh(conv)
    assert [(a["name"], a["outcome"]) for a in conv.state_json[TRANSFER_KEY]["attempts"]] == [
        ("Tom", "ringing")
    ]


async def test_screening_tells_them_who_and_asks_for_1(
    db: AsyncSession, client: AsyncClient, redirects: list
) -> None:
    """Whoever picks up hears the business, the caller, the emergency and the reason, and must press 1."""
    conv, _ = await _started(db, client, redirects)

    twiml = (await client.post(f"/api/v1/transfer/{conv.id}/screen?step=0", data={})).text

    assert '<Gather numDigits="1"' in twiml
    assert (
        "Avansa call for Mike&apos;s HVAC. Jane Doe has an emergency: burst pipe. Press 1 to take the call."
        in twiml.replace("'", "&apos;")
    )
    assert twiml.endswith("<Hangup/></Response>")


async def test_pressing_1_connects_and_marks_who_took_it(
    db: AsyncSession, client: AsyncClient, redirects: list
) -> None:
    """Tom presses 1: an empty response connects the call; the transfer and the escalation say Tom has it."""
    conv, _ = await _started(db, client, redirects)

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
    db: AsyncSession, client: AsyncClient, redirects: list, digits: str
) -> None:
    """Pressing another key (or nothing): their leg hangs up, recorded as declined, so the next person rings."""
    conv, _ = await _started(db, client, redirects)

    response = await client.post(
        f"/api/v1/transfer/{conv.id}/screen-result?step=0", data={"Digits": digits}
    )

    assert response.text == "<Response><Hangup/></Response>"
    await db.refresh(conv)
    assert conv.state_json[TRANSFER_KEY]["attempts"][0]["outcome"] == "declined"


async def test_after_a_connected_call_the_caller_leg_hangs_up(
    db: AsyncSession, client: AsyncClient, redirects: list
) -> None:
    """Tom took it and they finished talking: the call ends; nobody else rings."""
    conv, _ = await _started(db, client, redirects)
    await client.post(f"/api/v1/transfer/{conv.id}/screen-result?step=0", data={"Digits": "1"})

    response = await client.post(
        f"/api/v1/transfer/{conv.id}/after?step=0",
        data={"DialCallStatus": "completed", "To": _AI_LINE},
    )

    assert response.text == "<Response><Hangup/></Response>"


async def test_no_answer_rings_the_next_person(
    db: AsyncSession, client: AsyncClient, redirects: list, _env: list
) -> None:
    """Tom didn't answer: recorded as no_answer, Sara rings next (and gets her heads-up)."""
    conv, _ = await _started(db, client, redirects)

    twiml = (
        await client.post(
            f"/api/v1/transfer/{conv.id}/after?step=0",
            data={"DialCallStatus": "no-answer", "To": _AI_LINE},
        )
    ).text

    assert f">{_SARA}</Number>" in twiml and "after?step=1" in twiml
    assert _env[-1][0] == _SARA
    await db.refresh(conv)
    assert [(a["name"], a["outcome"]) for a in conv.state_json[TRANSFER_KEY]["attempts"]] == [
        ("Tom", "no_answer"),
        ("Sara", "ringing"),
    ]


async def test_raj_gets_no_heads_up_text_without_consent(
    db: AsyncSession, client: AsyncClient, redirects: list, _env: list
) -> None:
    """Raj never replied YES, so his phone rings but he gets no text."""
    conv, _ = await _started(db, client, redirects)
    await client.post(
        f"/api/v1/transfer/{conv.id}/after?step=0",
        data={"DialCallStatus": "no-answer", "To": _AI_LINE},
    )
    texts_before = len(_env)

    twiml = (
        await client.post(
            f"/api/v1/transfer/{conv.id}/after?step=1",
            data={"DialCallStatus": "busy", "To": _AI_LINE},
        )
    ).text

    assert f">{_RAJ}</Number>" in twiml
    assert len(_env) == texts_before


async def test_when_nobody_answers_the_caller_is_told_and_everyone_is_alerted(
    db: AsyncSession, client: AsyncClient, redirects: list, _env: list
) -> None:
    """All three rang out: the caller hears the fallback; everyone who said YES gets the urgent alert with a claim link."""
    conv, _ = await _started(db, client, redirects)
    for step in (0, 1):
        await client.post(
            f"/api/v1/transfer/{conv.id}/after?step={step}",
            data={"DialCallStatus": "no-answer", "To": _AI_LINE},
        )
    texts_before = len(_env)

    twiml = (
        await client.post(
            f"/api/v1/transfer/{conv.id}/after?step=2",
            data={"DialCallStatus": "no-answer", "To": _AI_LINE},
        )
    ).text

    assert "I couldn&apos;t reach anyone on the team right now" in twiml.replace("'", "&apos;")
    assert twiml.endswith("<Hangup/></Response>")
    alerts = _env[texts_before:]
    assert {to for to, _ in alerts} == {_TOM, _SARA, _ANN}
    assert all("URGENT" in body and "Take it: " in body for _, body in alerts)
    await db.refresh(conv)
    assert conv.state_json[TRANSFER_KEY]["status"] == "nobody_answered"


async def test_a_conversation_without_a_transfer_is_404(
    db: AsyncSession, client: AsyncClient
) -> None:
    _, conv = await _setup(db)
    assert (await client.post(f"/api/v1/transfer/{conv.id}/start", data={})).status_code == 404


async def test_a_request_without_twilios_signature_is_401(
    db: AsyncSession, client: AsyncClient, redirects: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Outside dev, the call script only answers Twilio: a missing signature is a 401."""
    _, conv = await _setup(db)
    await _tool(db, conv)
    monkeypatch.setattr(settings, "env", "prod")

    response = await client.post(f"/api/v1/transfer/{conv.id}/start", data={"To": _AI_LINE})

    assert response.status_code == 401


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

    assert (await client.get("/api/v1/alerts/live-transfer")).json() == {"mode": "off", "people": 1}


async def test_turning_it_on_with_nobody_to_ring_is_refused(
    db: AsyncSession, client: AsyncClient, deploys: list
) -> None:
    db.add(_business("off"))
    await db.commit()

    response = await client.put("/api/v1/alerts/live-transfer", json={"mode": "always"})

    assert response.status_code == 422
    assert "Nobody on the alert list takes live calls" in response.json()["detail"]


@pytest.mark.parametrize("mode", ["after_hours", "always", "off"])
async def test_changing_the_setting_saves_and_redeploys_the_phone_assistant(
    db: AsyncSession, client: AsyncClient, deploys: list, mode: str
) -> None:
    """Saving any mode stores it and pushes the new tool list to Vapi."""
    business, _ = await _setup(db, "off")
    business.settings_json = {**business.settings_json, "vapi_assistant_id": "asst_1"}
    await db.commit()

    response = await client.put("/api/v1/alerts/live-transfer", json={"mode": mode})

    assert response.json() == {"mode": mode, "people": 3}
    assert deploys == [str(BIZ_ID)]


@pytest.mark.parametrize(
    ("mode", "offered"), [("off", False), ("after_hours", True), ("always", True)]
)
async def test_the_tool_and_its_guidance_are_offered_on_the_phone_only_when_on(
    db: AsyncSession, mode: str, offered: bool
) -> None:
    """Vapi gets transfer_to_team and the prompt's guidance only when the setting isn't off; web chat never does."""
    business, _ = await _setup(db, mode)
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

    tool_names = [
        t["function"]["name"] for t in assistant["model"]["tools"] if t.get("type") == "function"
    ]
    assert ("transfer_to_team" in tool_names) is offered
    assert ("call transfer_to_team" in assistant["model"]["messages"][0]["content"]) is offered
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
            "If you're also saving the job with create_lead, leave its urgency \"normal\"",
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
    db.add(Agent(business_id=BIZ_ID, type="concierge", tone="warm", use_knowledge=False, voice_agent_enabled=True))
    await db.commit()

    prompt = (await AgentConfigService().render_vapi_assistant(str(BIZ_ID), db))["model"]["messages"][0]["content"]
    step_4 = next(line for line in prompt.splitlines() if line.startswith("4. Then call"))

    assert expected_step_4 in step_4
    assert "\n If you're" not in prompt
