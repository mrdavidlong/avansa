"""Tests for emergency escalation (docs/plans/escalation.md, Phase 1).

Covers:
  - which situations count as emergencies for a business (app.agents.emergency)
  - the Emergencies section of the system prompt
  - the shared escalation service (app.services.escalation): one alert per
    open escalation, urgent wording, the emergency upgrade, repeat callers
  - handoff_to_human and create_lead on the emergency path

send_sms is stubbed (same convention as test_owner_notifications.py), so no
test touches the network.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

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
from app.agents.emergency import UNIVERSAL_RULES, EmergencyRule, business_emergency_rules
from app.agents.tools.lead_tools import create_lead
from app.agents.tools.messaging import handoff_to_human
from app.models import Agent, Business, Conversation, Customer
from app.services.escalation import open_escalation
from app.services.sms import SmsResult

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("owner_phone_on_alert_list")]


@pytest.fixture(autouse=True)
def _schema_before_any_model(engine) -> None:  # noqa: ANN001
    """Create the test schema before any test here builds a model object.

    The suite's SQLite type swap (evals/isolated_db.py) runs at the first
    create_all, but SQLAlchemy caches column types when it first configures
    the mappers, which building any model triggers. A test that builds a
    Business before any schema exists leaves later tests binding UUIDs in
    the wrong format, so their lookups silently match nothing (BACKLOG,
    "SQLite type swap is order-dependent").
    """


_GAS_SAFETY_START = "If you smell gas, please leave the building now."


def _business(vertical: str = "hvac", **settings_overrides) -> Business:
    """A business with an owner alert phone, so alerts are attempted."""
    settings_json = {"notification_phone": "+12065551234"}
    settings_json.update(settings_overrides)
    return Business(
        id=uuid.uuid4(),
        name="Test HVAC",
        timezone="America/Los_Angeles",
        vertical=vertical,
        plan="standard",
        settings_json=settings_json,
    )


def _stub_sms(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record owner-alert SMS bodies instead of sending them; each gets a unique sid."""
    bodies: list[str] = []

    async def _fake_send_sms(db, to: str, body: str) -> SmsResult:  # noqa: ANN001
        bodies.append(body)
        return SmsResult(ok=True, status="sent", sid=f"SM_{len(bodies)}")

    monkeypatch.setattr("app.services.owner_notifications.send_sms", _fake_send_sms)
    return bodies


class _ToolContext:
    """Sets the agent context variables a tool reads, and resets them on exit."""

    def __init__(self, db: AsyncSession, business_id: uuid.UUID, conversation_id: object) -> None:
        self._values = [
            (db_session, db),
            (current_business_id, str(business_id)),
            (current_conversation_id, str(conversation_id)),
            # A phone call: these tests pin the phone wording (web chat
            # offers to bring a person into the chat instead).
            (current_source, "vapi_inbound"),
        ]
        self._tokens: list = []

    def __enter__(self) -> None:
        self._tokens = [var.set(value) for var, value in self._values]

    def __exit__(self, *exc: object) -> None:
        for (var, _), token in zip(self._values, self._tokens, strict=True):
            var.reset(token)


async def _conversation(
    db: AsyncSession, business: Business, customer: Customer | None = None
) -> Conversation:
    conv = Conversation(
        business_id=business.id,
        channel="phone",
        status="open",
        customer_id=customer.id if customer else None,
    )
    db.add(conv)
    await db.flush()
    return conv


async def _customer(db: AsyncSession, business: Business, phone: str = "+12065550100") -> Customer:
    customer = Customer(business_id=business.id, name="Jane Doe", phone=phone)
    db.add(customer)
    await db.flush()
    return customer


# ── Which situations are emergencies ────────────────────────────


def _symptoms(rules: list[EmergencyRule]) -> list[str]:
    return [rule.symptom for rule in rules]


@pytest.mark.parametrize(
    "vertical",
    [
        pytest.param("hvac", id="exact"),
        pytest.param("  HVAC ", id="case-and-spaces"),
    ],
)
async def test_hvac_business_gets_universal_then_hvac_defaults(vertical: str) -> None:
    """An HVAC business with no list of its own: the 911 rule first, then gas, CO, no heat, no cooling."""
    rules = business_emergency_rules(_business(vertical))

    assert rules[0] == UNIVERSAL_RULES[0]
    assert rules[1].symptom == "a gas smell or a suspected gas leak"
    assert rules[1].safety is not None and rules[1].safety.startswith(_GAS_SAFETY_START)
    assert len(rules) == len(UNIVERSAL_RULES) + 4


@pytest.mark.parametrize("vertical", ["med_spa", "medspa", "Med Spa", "MED-SPA"])
async def test_vertical_spellings_all_find_the_same_defaults(vertical: str) -> None:
    """Existing rows spell verticals differently; every spelling of med spa gets the med spa rules."""
    rules = business_emergency_rules(_business(vertical))

    assert any("filler injection" in symptom for symptom in _symptoms(rules))


@pytest.mark.parametrize("vertical", ["law_firm", "tax_accounting", "", "unknown thing"])
async def test_vertical_without_defaults_gets_only_the_universal_rules(vertical: str) -> None:
    """A law firm (or a blank vertical) has no trade emergencies, only "someone is in danger: call 911"."""
    assert business_emergency_rules(_business(vertical)) == list(UNIVERSAL_RULES)


async def test_no_business_gets_only_the_universal_rules() -> None:
    """Without a business there's nothing to look up; the 911 rule still applies."""
    assert business_emergency_rules(None) == list(UNIVERSAL_RULES)


async def test_owners_own_list_replaces_the_vertical_defaults() -> None:
    """An HVAC owner who set their own list gets exactly that list after the 911 rule, no gas default."""
    business = _business(
        "hvac",
        emergency_rules=[
            {"symptom": "boiler making a banging noise", "safety": "Turn the boiler off."}
        ],
    )

    rules = business_emergency_rules(business)

    assert rules == [
        *UNIVERSAL_RULES,
        EmergencyRule("boiler making a banging noise", "Turn the boiler off."),
    ]


async def test_an_empty_own_list_means_no_vertical_defaults() -> None:
    """An owner who cleared every rule keeps only the universal 911 rule, not the defaults."""
    assert business_emergency_rules(_business("hvac", emergency_rules=[])) == list(UNIVERSAL_RULES)


async def test_malformed_owner_entries_are_skipped_not_raised() -> None:
    """Bad rows from Settings (not a dict, no symptom, blank safety) never break the prompt."""
    business = _business(
        "hvac",
        emergency_rules=[
            "just a string",
            {"safety": "no symptom here"},
            {"symptom": "   "},
            {"symptom": "frozen pipes", "safety": "   "},
        ],
    )

    rules = business_emergency_rules(business)

    assert rules == [*UNIVERSAL_RULES, EmergencyRule("frozen pipes", None)]


# ── The Emergencies section of the prompt ───────────────────────


async def _prompt_for(db: AsyncSession, vertical: str) -> str:
    business = _business(vertical)
    db.add(business)
    db.add(Agent(business_id=business.id, type="concierge", tone="warm", use_knowledge=False))
    await db.flush()
    return await AgentConfigService().render_system_prompt(str(business.id), db)


async def test_hvac_prompt_lists_gas_with_its_exact_safety_words(db: AsyncSession) -> None:
    """The HVAC prompt names the gas emergency, quotes its safety words verbatim, and says how to escalate."""
    prompt = await _prompt_for(db, "hvac")

    assert "# Emergencies" in prompt
    assert "a gas smell or a suspected gas leak" in prompt
    assert f'"{_GAS_SAFETY_START}' in prompt
    assert 'trigger "emergency"' in prompt
    assert "ask ONE short question to confirm" in prompt


async def test_law_firm_prompt_lists_only_the_universal_rule(db: AsyncSession) -> None:
    """A law firm's prompt still has the Emergencies section, but no trade rules like gas leaks."""
    prompt = await _prompt_for(db, "law_firm")

    assert "Please call 911 right now." in prompt
    assert "gas smell" not in prompt


# ── The shared escalation service ───────────────────────────────


async def test_first_escalation_flags_the_conversation_and_alerts_once(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new callback request: needs_review with trigger and reason saved, one "needs a callback" text."""
    bodies = _stub_sms(monkeypatch)
    business = _business()
    db.add(business)
    conv = await _conversation(db, business)

    opened = await open_escalation(
        db,
        business,
        conv,
        trigger="customer_requested",
        reason="Billing question.",
        customer_name="Jane",
    )

    assert opened.alert == "alerted"
    assert (conv.escalation_status, conv.escalation_trigger, conv.escalation_reason) == (
        "needs_review",
        "customer_requested",
        "Billing question.",
    )
    assert len(bodies) == 1
    assert bodies[0].startswith("Test HVAC: Jane needs a callback - Billing question. Take it: ")


async def test_emergency_alert_is_marked_urgent(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An emergency's alert starts with URGENT and asks the team to call, in plain ASCII."""
    bodies = _stub_sms(monkeypatch)
    business = _business()
    db.add(business)
    conv = await _conversation(db, business)

    await open_escalation(
        db, business, conv, trigger="emergency", reason="gas smell in kitchen", customer_name=None
    )

    assert len(bodies) == 1
    assert bodies[0].startswith(
        "Test HVAC: URGENT - A customer has an emergency - gas smell in kitchen."
    )
    assert "Call them as soon as you can" in bodies[0]
    assert bodies[0].isascii()


@pytest.mark.parametrize(
    ("first_trigger", "second_trigger", "expected_alerts", "expected_trigger"),
    [
        pytest.param(
            "customer_requested",
            "agent_judgment",
            1,
            "customer_requested",
            id="normal-then-normal-no-new-alert",
        ),
        pytest.param(
            "customer_requested",
            "emergency",
            2,
            "emergency",
            id="normal-then-emergency-upgrades-and-alerts",
        ),
        pytest.param("emergency", "emergency", 1, "emergency", id="emergency-twice-no-new-alert"),
        pytest.param(
            "emergency", "customer_requested", 1, "emergency", id="emergency-not-downgraded"
        ),
    ],
)
async def test_a_second_escalation_on_an_open_conversation(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    first_trigger: str,
    second_trigger: str,
    expected_alerts: int,
    expected_trigger: str,
) -> None:
    """While an escalation is open, only an upgrade to an emergency sends another alert; nothing downgrades it."""
    bodies = _stub_sms(monkeypatch)
    business = _business()
    db.add(business)
    conv = await _conversation(db, business)

    await open_escalation(
        db, business, conv, trigger=first_trigger, reason="first", customer_name="Jane"
    )
    await open_escalation(
        db, business, conv, trigger=second_trigger, reason="second", customer_name="Jane"
    )

    assert len(bodies) == expected_alerts
    assert conv.escalation_trigger == expected_trigger
    if expected_alerts == 2:
        assert bodies[1].startswith("Test HVAC: URGENT - Jane has an emergency - second.")


async def test_a_handled_escalation_reopens_and_alerts_again(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After the owner marked it handled, a new escalation is a new problem: reopened, alerted again."""
    bodies = _stub_sms(monkeypatch)
    business = _business()
    db.add(business)
    conv = await _conversation(db, business)
    await open_escalation(
        db, business, conv, trigger="agent_judgment", reason="first", customer_name=None
    )
    conv.escalation_status = "handled"
    conv.escalation_handled_at = datetime.now(UTC)

    opened = await open_escalation(
        db, business, conv, trigger="agent_judgment", reason="again", customer_name=None
    )

    assert opened.alert == "alerted"
    assert conv.escalation_status == "needs_review"
    assert conv.escalation_handled_at is None
    assert len(bodies) == 2


async def test_repeat_caller_gets_a_called_again_note_not_a_second_full_alert(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Jane's flood is still open from her first call; her second call flags itself and texts "called again"."""
    bodies = _stub_sms(monkeypatch)
    business = _business()
    db.add(business)
    jane = await _customer(db, business)
    first_call = await _conversation(db, business, jane)
    second_call = await _conversation(db, business, jane)
    await open_escalation(
        db, business, first_call, trigger="emergency", reason="flooding", customer_name="Jane"
    )

    opened = await open_escalation(
        db,
        business,
        second_call,
        trigger="emergency",
        reason="still flooding",
        customer_name="Jane",
    )

    assert opened.alert == "repeat_caller"
    assert opened.earlier_conversation_id == str(first_call.id)
    assert second_call.escalation_status == "needs_review"
    assert len(bodies) == 2
    assert bodies[1].startswith(
        "Test HVAC: URGENT - Jane called again about their emergency - still flooding."
    )


async def test_repeat_caller_with_a_normal_request_says_called_again(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A repeat callback request (not an emergency) gets the plain "called again about their open request" note."""
    bodies = _stub_sms(monkeypatch)
    business = _business()
    db.add(business)
    jane = await _customer(db, business)
    await open_escalation(
        db,
        business,
        await _conversation(db, business, jane),
        trigger="customer_requested",
        reason="bill",
        customer_name="Jane",
    )

    await open_escalation(
        db,
        business,
        await _conversation(db, business, jane),
        trigger="customer_requested",
        reason="bill again",
        customer_name="Jane",
    )

    assert bodies[1].startswith(
        "Test HVAC: Jane called again about their open request - bill again."
    )


async def test_an_earlier_escalation_that_was_handled_does_not_count_as_open(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Jane's earlier problem was marked handled, so her new call is a fresh escalation with a full alert."""
    bodies = _stub_sms(monkeypatch)
    business = _business()
    db.add(business)
    jane = await _customer(db, business)
    earlier = await _conversation(db, business, jane)
    await open_escalation(
        db, business, earlier, trigger="customer_requested", reason="old", customer_name="Jane"
    )
    earlier.escalation_status = "handled"
    earlier.escalation_handled_at = datetime.now(UTC)

    opened = await open_escalation(
        db,
        business,
        await _conversation(db, business, jane),
        trigger="customer_requested",
        reason="new",
        customer_name="Jane",
    )

    assert opened.alert == "alerted"
    assert "needs a callback - new." in bodies[1]


async def test_a_conversation_without_a_customer_is_never_treated_as_a_repeat(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two anonymous chats both escalated: with no customer to match, each gets a full alert."""
    bodies = _stub_sms(monkeypatch)
    business = _business()
    db.add(business)

    for reason in ("first", "second"):
        opened = await open_escalation(
            db,
            business,
            await _conversation(db, business),
            trigger="agent_judgment",
            reason=reason,
            customer_name=None,
        )
        assert opened.alert == "alerted"
    assert len(bodies) == 2


async def test_another_businesss_open_escalation_is_never_matched(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tenant isolation: an open escalation at a different business never makes this one a "repeat"."""
    _stub_sms(monkeypatch)
    ours, theirs = _business(), _business()
    db.add_all([ours, theirs])
    jane = await _customer(db, ours)
    # Same customer id on the other business's conversation: only the
    # business filter can keep it out.
    other = Conversation(business_id=theirs.id, channel="phone", status="open", customer_id=jane.id)
    db.add(other)
    await db.flush()
    await open_escalation(
        db, theirs, other, trigger="customer_requested", reason="theirs", customer_name="Jane"
    )

    opened = await open_escalation(
        db,
        ours,
        await _conversation(db, ours, jane),
        trigger="customer_requested",
        reason="ours",
        customer_name="Jane",
    )

    assert opened.alert == "alerted"


# ── handoff_to_human on the emergency path ──────────────────────


async def test_emergency_handoff_tells_the_customer_it_is_urgent_without_a_time(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An emergency handoff with a number: URGENT alert, and the agent is told to say "as soon as possible", no time."""
    bodies = _stub_sms(monkeypatch)
    business = _business()
    db.add(business)
    conv = await _conversation(db, business)

    with _ToolContext(db, business.id, conv.id):
        result = await handoff_to_human.ainvoke(
            {
                "reason": "Gas smell in the basement",
                "trigger": "emergency",
                "customer_name": "Jane Doe",
                "customer_phone": "2065550100",
            }
        )

    assert "URGENT" in result
    assert "as soon as possible" in result
    assert "Do not promise a specific time" in result
    assert "business day" not in result
    assert conv.escalation_trigger == "emergency"
    assert len(bodies) == 1 and bodies[0].startswith(
        "Test HVAC: URGENT - Jane Doe has an emergency"
    )


async def test_handoff_upgrading_an_open_callback_to_an_emergency_alerts_again(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ "I'd like a callback" then "now I smell gas": the second handoff is news, so a second, urgent alert goes out."""
    bodies = _stub_sms(monkeypatch)
    business = _business()
    db.add(business)
    conv = await _conversation(db, business)

    with _ToolContext(db, business.id, conv.id):
        await handoff_to_human.ainvoke(
            {
                "reason": "wants a callback",
                "trigger": "customer_requested",
                "customer_phone": "2065550100",
            }
        )
        result = await handoff_to_human.ainvoke(
            {"reason": "now smells gas", "trigger": "emergency"}
        )

    assert len(bodies) == 2
    assert "URGENT" in bodies[1]
    assert "URGENT" in result


# ── create_lead on the emergency path ───────────────────────────


async def _create_lead(
    db: AsyncSession, business: Business, conversation_id: object, urgency: str
) -> str:
    with _ToolContext(db, business.id, conversation_id):
        return await create_lead.ainvoke(
            {
                "customer_name": "Sam Lee",
                "customer_phone": "2065550100",
                "service_type": "Furnace repair",
                "urgency": urgency,
            }
        )


async def test_emergency_lead_escalates_with_one_urgent_alert_and_no_lead_alert(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An emergency job is an escalation: Needs Human + one URGENT text, not a "New lead" text as well."""
    bodies = _stub_sms(monkeypatch)
    business = _business()
    db.add(business)
    conv = await _conversation(db, business)

    result = await _create_lead(db, business, conv.id, "emergency")

    assert result.startswith("URGENT: this is an emergency and the team was alerted.")
    assert (conv.escalation_status, conv.escalation_trigger) == ("needs_review", "emergency")
    assert conv.escalation_reason == "emergency: Furnace repair"
    assert len(bodies) == 1
    assert bodies[0].startswith(
        "Test HVAC: URGENT - Sam Lee has an emergency - emergency: Furnace repair."
    )
    assert "New lead" not in bodies[0]


async def test_normal_lead_sends_the_lead_alert_and_does_not_escalate(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A routine job keeps today's behavior: one "New lead" text, no Needs Human flag."""
    bodies = _stub_sms(monkeypatch)
    business = _business()
    db.add(business)
    conv = await _conversation(db, business)

    result = await _create_lead(db, business, conv.id, "normal")

    assert conv.escalation_status is None
    assert len(bodies) == 1 and "New lead - Sam Lee" in bodies[0]
    assert "URGENT" not in result


async def test_a_lead_upgraded_to_an_emergency_later_escalates_once(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Routine lead first, then "now it's flooding" on the second call: one lead text, then one URGENT text."""
    bodies = _stub_sms(monkeypatch)
    business = _business()
    db.add(business)
    conv = await _conversation(db, business)

    await _create_lead(db, business, conv.id, "normal")
    result = await _create_lead(db, business, conv.id, "emergency")
    await _create_lead(db, business, conv.id, "emergency")

    assert result.startswith("URGENT")
    assert conv.escalation_trigger == "emergency"
    assert len(bodies) == 2
    assert "URGENT" in bodies[1]


async def test_emergency_lead_then_emergency_handoff_still_sends_one_alert(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent saves the emergency job and then also calls handoff_to_human: the team still gets one text."""
    bodies = _stub_sms(monkeypatch)
    business = _business()
    db.add(business)
    conv = await _conversation(db, business)

    await _create_lead(db, business, conv.id, "emergency")
    with _ToolContext(db, business.id, conv.id):
        result = await handoff_to_human.ainvoke({"reason": "gas smell", "trigger": "emergency"})

    assert len(bodies) == 1
    assert "Already escalated" in result


async def test_emergency_lead_without_a_linked_conversation_still_alerts_as_urgent_lead(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the conversation couldn't be resolved (raw Vapi call id), there's nothing to flag, so the URGENT lead text still goes out."""
    bodies = _stub_sms(monkeypatch)
    business = _business()
    db.add(business)
    await db.flush()

    result = await _create_lead(db, business, "call-abc-not-a-uuid", "emergency")

    assert len(bodies) == 1
    assert "New lead (URGENT) - Sam Lee" in bodies[0]
    assert not result.startswith("URGENT")
    escalated = await db.scalars(
        select(Conversation).where(Conversation.escalation_status.is_not(None))
    )
    assert escalated.all() == []
