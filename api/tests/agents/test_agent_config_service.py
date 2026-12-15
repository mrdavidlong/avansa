"""Tests for AgentConfigService — system prompt rendering and Vapi JSON shape."""

from __future__ import annotations

import json
import re
import uuid

import httpx
import pytest
import pytest_asyncio
import respx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.config import AgentConfigService
from app.models import Agent, Business, Conversation, Provider, ServiceCatalogItem

BUSINESS_ID = uuid.uuid4()
# Fragments of the LiquidJS expression Vapi renders per call into the caller's
# number in spoken digit groups ("4 2 5, 8 3 0, 8 2 2 0"). They must reach Vapi
# literally, not be consumed by our own Jinja rendering.
CALLER_ID_AREA_CODE_LIQUID = '{{ customer.number | slice: 2, 3 | split: "" | join: " " }}'
CALLER_ID_FALLBACK_LIQUID = "{% else %}unknown{% endif %}"
# The old bare placeholder handed the model raw E.164 (+14258308220) to
# reformat itself, and it dropped and swapped digits on a live call.
BARE_CALLER_ID_PLACEHOLDER = "{{customer.number}}"
_svc = AgentConfigService()


@pytest_asyncio.fixture
async def seeded(db: AsyncSession):
    """Seed a business with a concierge agent and two services."""
    biz = Business(
        id=BUSINESS_ID,
        name="Glow Med Spa",
        timezone="America/New_York",
        vertical="medspa",
        plan="standard",
        settings_json={
            "address": "Miami, FL",
            "hours": {
                "Mon–Sat": {"open": "10:00 AM", "close": "7:00 PM"},
            },
            # Exercise the full booking toolset in the rendered Vapi assistant.
            "booking_mode": "calendar",
        },
    )
    db.add(biz)

    db.add(
        Agent(
            business_id=BUSINESS_ID,
            type="concierge",
            instructions="Always mention our loyalty program.",
            tone="warm",
            use_knowledge=True,
            voice_agent_enabled=True,
        )
    )

    for name, pmin, pmax in [
        ("Botox Consultation", 0, 0),
        ("HydraFacial", 150, 250),
    ]:
        db.add(
            ServiceCatalogItem(
                business_id=BUSINESS_ID,
                name=name,
                duration_min=45,
                price_range_min=pmin or None,
                price_range_max=pmax or None,
                intake_schema_json={},
                resources_required_json={},
            )
        )

    await db.flush()
    return biz


@pytest.mark.asyncio
async def test_render_system_prompt_contains_business_name(
    db: AsyncSession, seeded: Business
) -> None:
    prompt = await _svc.render_system_prompt(str(BUSINESS_ID), db)
    assert "Glow Med Spa" in prompt


@pytest.mark.asyncio
async def test_render_system_prompt_contains_services(db: AsyncSession, seeded: Business) -> None:
    prompt = await _svc.render_system_prompt(str(BUSINESS_ID), db)
    assert "HydraFacial" in prompt


@pytest.mark.asyncio
async def test_render_system_prompt_prioritizes_structured_service_data(
    db: AsyncSession, seeded: Business
) -> None:
    prompt = await _svc.render_system_prompt(str(BUSINESS_ID), db)

    assert "Source priority" in prompt
    assert "authoritative for service names, service durations, and service price ranges" in prompt
    assert "If search_knowledge conflicts" in prompt


@pytest.mark.asyncio
async def test_render_system_prompt_contains_owner_instructions(
    db: AsyncSession, seeded: Business
) -> None:
    prompt = await _svc.render_system_prompt(str(BUSINESS_ID), db)
    assert "loyalty program" in prompt


@pytest.mark.asyncio
async def test_render_system_prompt_tells_agent_to_collect_contact_before_handoff(
    db: AsyncSession, seeded: Business
) -> None:
    """Regression: a bare handoff_to_human on a brand-new conversation left
    the Inbox showing "Unknown customer" with nothing to call back. The
    rendered prompt must tell the agent to ask for name/phone before
    escalating when it isn't already on file.
    """
    prompt = await _svc.render_system_prompt(str(BUSINESS_ID), db)
    assert "best callback number" in prompt
    assert "customer_name" in prompt and "customer_phone" in prompt


# Phrases that together make up the voice-only name-confirmation rule.
_NAME_CONFIRMATION_PHRASES = [
    "Never guess or swap in a more common name",
    "ALWAYS read it back and confirm",
    "Could you spell that for me?",
    "Is that Jenny with a Y, or I-E?",
    "call update_customer_contact with the corrected name",
    "repeat back the letters you understood",
    "Allow up to three rounds",
    "If the caller wants to keep trying after that, keep going",
    '"name_spelling_unconfirmed"',
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("for_vapi", "expected"), [(True, True), (False, False)])
async def test_render_system_prompt_name_confirmation_is_voice_only(
    db: AsyncSession, seeded: Business, for_vapi: bool, expected: bool
) -> None:
    """Speech-to-text turns uncommon names into similar common ones, and the
    model never sees transcription confidence, so the voice prompt must make
    the agent read the name back and ask for spelling when unsure, never
    silently swapping in a popular name. Web chat customers type their
    names, so the rule is left out of the chat prompt.
    """
    prompt = await _svc.render_system_prompt(str(BUSINESS_ID), db, for_vapi=for_vapi)
    for phrase in _NAME_CONFIRMATION_PHRASES:
        assert (phrase in prompt) is expected, phrase


@pytest.mark.asyncio
@pytest.mark.parametrize(("for_vapi", "expected"), [(True, True), (False, False)])
async def test_render_system_prompt_offers_caller_id_number_on_voice_only(
    db: AsyncSession, seeded: Business, for_vapi: bool, expected: bool
) -> None:
    """On a phone call the agent should offer the caller-ID number instead of
    asking for one from scratch. The number reaches the prompt through Vapi's
    per-call customer.number variable, so the template must emit the Liquid
    expression literally (escaped from Jinja) for Vapi to fill in. Web chat
    has no caller ID, so the rule stays out of the chat prompt.
    """
    prompt = await _svc.render_system_prompt(str(BUSINESS_ID), db, for_vapi=for_vapi)
    assert (CALLER_ID_AREA_CODE_LIQUID in prompt) is expected
    assert (CALLER_ID_FALLBACK_LIQUID in prompt) is expected
    assert ("I see you're calling from" in prompt) is expected
    assert ("ask for their number normally" in prompt) is expected


# Concrete values a model could copy verbatim instead of using the real one:
# phone numbers and UUIDs. Both have bitten us: an example lead UUID in a tool
# description, and an example caller number in the voice prompt (2026-10-02).
_COPYABLE_VALUE_PATTERNS = {
    "phone number": re.compile(r"\d{3}\D{0,2}\d{3}\D?\d{4}"),
    "uuid": re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("booking_mode", ["none", "preferred_time", "booking_link", "calendar"])
@pytest.mark.parametrize("for_vapi", [True, False])
async def test_prompt_has_no_copyable_example_values(
    db: AsyncSession, seeded: Business, booking_mode: str, for_vapi: bool
) -> None:
    """Guard for the whole prompt, not one rule: with no business phone on file,
    nothing in the rendered prompt may look like a phone number or a UUID.
    Any such value would be template example text, which a model can read out
    or pass to a tool as if it were real. Use a placeholder like
    <the caller-ID number> instead. See tasks/lessons.md L24.
    """
    seeded.business_phone = None
    seeded.settings_json = {
        **seeded.settings_json,
        "booking_mode": booking_mode,
        "booking_link_url": "https://cal.com/example",
    }
    await db.flush()

    prompt = await _svc.render_system_prompt(str(BUSINESS_ID), db, for_vapi=for_vapi)

    for kind, pattern in _COPYABLE_VALUE_PATTERNS.items():
        match = pattern.search(prompt)
        assert match is None, (
            f"{kind} {match.group(0)!r} in prompt: {prompt[max(0, match.start() - 120) : match.end() + 40]!r}"
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("booking_mode", ["none", "preferred_time", "booking_link", "calendar"])
@pytest.mark.parametrize("for_vapi", [True, False])
async def test_saved_claim_only_after_a_saving_tool_and_no_invented_scope(
    db: AsyncSession, seeded: Business, booking_mode: str, for_vapi: bool
) -> None:
    """In every booking mode, on chat and phone: the prompt allows "I have
    your information saved" only once create_lead succeeded (it used to say
    it unconditionally, and the agent then claimed saves that never
    happened), and it never names a kind of customer or job as an example
    of what the business doesn't do (naming "residential" planted it)."""
    seeded.settings_json = {
        **seeded.settings_json,
        "booking_mode": booking_mode,
        "booking_link_url": "https://cal.com/example",
    }
    await db.flush()

    prompt = await _svc.render_system_prompt(str(BUSINESS_ID), db, for_vapi=for_vapi)

    assert 'Say "I have your information saved"' not in prompt
    assert 'Once create_lead has succeeded, you can say "I have your information saved"' in prompt
    assert "Never tell the customer their information is saved" in prompt
    assert "residential" not in prompt.lower()
    assert "commercial" not in prompt.lower()


@pytest.mark.asyncio
@pytest.mark.parametrize("booking_mode", ["none", "preferred_time", "booking_link", "calendar"])
@pytest.mark.parametrize("for_vapi", [True, False])
async def test_prompt_treats_free_as_a_price(
    db: AsyncSession, seeded: Business, booking_mode: str, for_vapi: bool
) -> None:
    """In every booking mode, on chat and phone: the prompt says "free" and
    other cost words are prices, so the agent offers "an in-home estimate",
    not "a free estimate" the business never offered (the Test Lab caught it
    in 3 of 16 price chats, 2026-12-14 and 15)."""
    seeded.settings_json = {
        **seeded.settings_json,
        "booking_mode": booking_mode,
        "booking_link_url": "https://cal.com/example",
    }
    await db.flush()

    prompt = await _svc.render_system_prompt(str(BUSINESS_ID), db, for_vapi=for_vapi)

    assert "Words about cost are prices too." in prompt
    assert 'Offer "an in-home estimate", not "a free estimate"' in prompt


@pytest.mark.asyncio
async def test_none_mode_saves_the_lead_in_the_same_turn(
    db: AsyncSession, seeded: Business
) -> None:
    """None mode: create_lead is called in the turn the name, phone and
    service arrive, before replying (gpt-4o skipped it in 6 of 12 runs when
    all three came in the first message)."""
    seeded.settings_json = {**seeded.settings_json, "booking_mode": "none"}
    await db.flush()

    prompt = await _svc.render_system_prompt(str(BUSINESS_ID), db)

    assert "call create_lead right away, in that same turn and before you reply" in prompt


@pytest.mark.asyncio
async def test_caller_id_rule_has_no_example_phone_number(
    db: AsyncSession, seeded: Business
) -> None:
    """Regression (2026-10-02): the rule's example sentence used a concrete
    number ("I see you're calling from 206-123-4578"), and on a live call the
    model read that example out instead of the caller's real number. The
    rule must point at the Liquid caller-ID expression only, with no
    phone-number-like digits a model could copy.
    """
    prompt = await _svc.render_system_prompt(str(BUSINESS_ID), db, for_vapi=True)
    start = prompt.index("The caller's phone number from caller ID")
    # The rule's own sub-bullets are indented; the next top-level bullet ends it.
    end = prompt.find("\n- ", start)
    rule = prompt[start : end if end != -1 else len(prompt)]
    assert CALLER_ID_AREA_CODE_LIQUID in rule
    assert not re.search(r"\d{3}\D{0,2}\d{3}\D?\d{4}", rule), rule


@pytest.mark.asyncio
async def test_caller_id_reaches_model_preformatted_not_raw(
    db: AsyncSession, seeded: Business
) -> None:
    """Regression (2026-10-02): the prompt held the raw caller ID
    (+14258308220) and told the model to drop the +1 and group the digits
    itself; on a live call it said "4 2 5 8 3 8 2 2 0", a 9-digit garble. Vapi
    now formats the number into spoken groups before the model sees it, so
    the prompt must not tell the model to regroup it, nor carry the bare
    placeholder.
    """
    prompt = await _svc.render_system_prompt(str(BUSINESS_ID), db, for_vapi=True)
    assert BARE_CALLER_ID_PLACEHOLDER not in prompt
    assert "without the +1 country code" not in prompt
    assert "Copy the caller-ID number above exactly as written" in prompt
    # Jinja's trim_blocks ate the newline after {% endraw %}, gluing the number
    # onto the next bullet in production ("+14258308220  - When you need...").
    assert CALLER_ID_FALLBACK_LIQUID + "\n  - When you need a callback number" in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("for_vapi", [True, False])
async def test_default_intake_asks_name_and_number_separately(
    db: AsyncSession, seeded: Business, for_vapi: bool
) -> None:
    """Regression (2026-10-02): step 3 asked "name and best callback number"
    in one question; on a call the agent added the caller-ID check in the
    same turn, the caller said "Yes" to the number, and the name was never
    collected. Name and number are now separate intake steps."""
    prompt = await _svc.render_system_prompt(str(BUSINESS_ID), db, for_vapi=for_vapi)
    assert "What is your name and best callback number" not in prompt
    assert "3. What is your name? (required" in prompt
    assert "4. Best callback number (required — ask only after you have their name)" in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("booking_mode", "asks_urgency"),
    [("none", True), ("preferred_time", True), ("calendar", True), ("booking_link", False)],
)
@pytest.mark.parametrize("for_vapi", [True, False])
async def test_booking_link_intake_skips_urgency_question(
    db: AsyncSession, seeded: Business, booking_mode: str, asks_urgency: bool, for_vapi: bool
) -> None:
    """Regression (2026-10-02): in booking_link mode the agent asked "How soon
    do you need the bay?", the customer answered with a time, and the agent
    could only send the link anyway. The customer picks their time on the
    link, so booking_link drops the urgency step (and renumbers the rest);
    every other mode keeps it."""
    seeded.settings_json = {
        **seeded.settings_json,
        "booking_mode": booking_mode,
        "booking_link_url": "https://cal.com/glow",
    }
    await db.flush()

    prompt = await _svc.render_system_prompt(str(BUSINESS_ID), db, for_vapi=for_vapi)

    assert ("2. How urgent is the service request?" in prompt) is asks_urgency
    name_step = 3 if asks_urgency else 2
    assert f"{name_step}. What is your name? (required" in prompt
    assert f"{name_step + 1}. Best callback number (required" in prompt
    assert f"{name_step + 2}. Other information" in prompt
    assert ("Never ask how soon or when the customer needs the service" in prompt) is (
        not asks_urgency
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("for_vapi", "expected"), [(True, True), (False, False)])
async def test_caller_id_rule_never_shares_a_turn_with_the_name_question(
    db: AsyncSession, seeded: Business, for_vapi: bool, expected: bool
) -> None:
    """Same 2026-10-02 call: the name question and the caller-ID question
    went out together, so only the second was answered. Voice only, since
    web chat has no caller ID."""
    prompt = await _svc.render_system_prompt(str(BUSINESS_ID), db, for_vapi=for_vapi)
    assert (
        "Never offer the caller-ID number in the same turn as asking for their name" in prompt
    ) is expected


@pytest.mark.asyncio
async def test_booking_link_voice_asks_name_before_texting_link(
    db: AsyncSession, seeded: Business
) -> None:
    """Regression (2026-10-02): the voice booking-link rule said "First collect
    their callback number", so the agent texted the link without ever getting
    a name. The name now comes first, then the number, then create_lead, then
    consent, so the text and the lead carry the customer's name."""
    seeded.settings_json = {
        **seeded.settings_json,
        "booking_mode": "booking_link",
        "booking_link_url": "https://cal.com/glow",
    }
    await db.flush()

    prompt = await _svc.render_system_prompt(str(BUSINESS_ID), db, for_vapi=True)

    rule_start = prompt.index("your primary action is to TEXT THEM THE BOOKING LINK")
    rule = prompt[rule_start : prompt.index("\n", rule_start)]
    name_at = rule.index("First get their name")
    assert name_at < rule.index("collect their callback number")
    assert rule.index("collect their callback number") < rule.index("call create_lead")
    assert rule.index("call create_lead") < rule.index("ask permission")
    # A caller who won't give a name still gets the link.
    assert "If they'd rather not give a name, don't press" in rule
    assert "only after you've asked for their name" in prompt


@pytest.mark.asyncio
async def test_render_system_prompt_warm_tone(db: AsyncSession, seeded: Business) -> None:
    prompt = await _svc.render_system_prompt(str(BUSINESS_ID), db)
    # warm tone block is present
    assert "empathetic" in prompt.lower() or "warm" in prompt.lower()


@pytest.mark.asyncio
@pytest.mark.parametrize("for_vapi", [False, True], ids=["web-chat", "phone"])
async def test_render_system_prompt_leaves_out_the_current_time(
    db: AsyncSession, seeded: Business, for_vapi: bool
) -> None:
    """The rendered prompt has no clock on either channel. Web chat sends the time
    separately (test_chat_prompt_layout.py) and Vapi adds it to phone calls."""
    prompt = await _svc.render_system_prompt(str(BUSINESS_ID), db, for_vapi=for_vapi)
    assert "Today is" not in prompt


@pytest.mark.asyncio
async def test_render_system_prompt_rechecks_unlisted_exact_times(
    db: AsyncSession, seeded: Business
) -> None:
    prompt = await _svc.render_system_prompt(str(BUSINESS_ID), db)

    assert "asks about a specific time that was NOT in the slots you just offered" in prompt
    assert "Call get_availability again with the same date plus that exact time" in prompt
    assert "do not answer from the old list" in prompt
    assert "A little earlier" in prompt
    assert "not earliest in the day" in prompt
    assert "surface ALL returned near-time options up to THREE" in prompt
    assert "exact, nearest earlier, and nearest later" in prompt
    assert "Little earlier/later requests should present the two nearest returned options" in prompt
    assert "asks for the earliest/first or latest/last available slot on a day" in prompt
    assert 'same date plus "earliest"' in prompt
    assert 'same date plus "latest"' in prompt
    assert "carry the latest/last preference to that new day" in prompt


@pytest.mark.asyncio
async def test_conversation_state_prompt_warns_last_slots_are_not_complete(
    db: AsyncSession, seeded: Business
) -> None:
    from app.agents.graph import _build_conversation_state_prompt

    conversation_id = uuid.uuid4()
    db.add(
        Conversation(
            id=conversation_id,
            business_id=BUSINESS_ID,
            channel="web",
            external_thread_id="thread_state_prompt",
            state_json={
                "last_offered_slots": [
                    {
                        "label": "Monday June 22, 8:00 AM to 9:30 AM",
                        "service_name": "Botox Consultation",
                        "provider_id": str(uuid.uuid4()),
                        "start_time": "2026-06-22T15:00:00+00:00",
                    }
                ]
            },
        )
    )
    await db.flush()

    prompt = await _build_conversation_state_prompt(
        business_id=str(BUSINESS_ID),
        conversation_id=str(conversation_id),
        db=db,
    )

    assert prompt is not None
    assert "not a complete list for the whole day" in prompt
    assert "specific time not listed here" in prompt
    assert "call get_availability again" in prompt
    assert "a little earlier/later" in prompt
    assert "earliest or first available slot on that day" in prompt
    assert "latest or last available slot on that day" in prompt
    assert "carry that latest/last preference to the new day" in prompt


@pytest.mark.asyncio
async def test_render_vapi_assistant_valid_shape(db: AsyncSession, seeded: Business) -> None:
    from app.core.config import settings

    original_webhook_url = settings.webhook_url
    original_webhook_secret = settings.vapi_webhook_secret
    settings.webhook_url = "https://example.ngrok-free.dev"  # type: ignore[assignment]
    # Pin secret=None so this test owns the "no secret configured" branch
    # and the with-secret branch lives in its own test below.
    settings.vapi_webhook_secret = None  # type: ignore[assignment]

    try:
        vapi_json = await _svc.render_vapi_assistant(str(BUSINESS_ID), db)
    finally:
        settings.webhook_url = original_webhook_url  # type: ignore[assignment]
        settings.vapi_webhook_secret = original_webhook_secret  # type: ignore[assignment]

    assert vapi_json["model"]["provider"] in ("anthropic", "openai")
    assert vapi_json["model"]["model"]  # non-empty string
    assert vapi_json["transcriber"]["provider"] == "deepgram"
    assert vapi_json["server"] == {
        "url": "https://example.ngrok-free.dev/api/v1/vapi/webhook",
        "timeoutSeconds": 20,
    }
    assert "serverUrl" not in vapi_json
    assert "firstMessage" in vapi_json
    # System prompt in the messages array.
    system_msg = vapi_json["model"]["messages"][0]
    assert system_msg["role"] == "system"
    assert len(system_msg["content"]) > 100
    # Vapi fills this per call with the caller-ID number; it must reach Vapi as
    # a literal Liquid expression, not be consumed by our own Jinja rendering.
    assert CALLER_ID_AREA_CODE_LIQUID in system_msg["content"]
    assert CALLER_ID_FALLBACK_LIQUID in system_msg["content"]
    # Business name in metadata.
    assert vapi_json["metadata"]["business_id"] == str(BUSINESS_ID)


@pytest.mark.asyncio
async def test_render_vapi_assistant_does_not_include_copyable_lead_id_example(
    db: AsyncSession, seeded: Business
) -> None:
    vapi_json = await _svc.render_vapi_assistant(str(BUSINESS_ID), db)
    tools_json = json.dumps(vapi_json["model"]["tools"])

    assert "4448d3f4-ce8d-439d-aca3-4283f2f7b4c9" not in tools_json
    assert "do not invent or copy example IDs" in tools_json


@pytest.mark.asyncio
async def test_render_vapi_assistant_never_writes_server_secret(
    db: AsyncSession, seeded: Business
) -> None:
    """Webhook auth is configured org-level in Vapi (Bearer credential), not
    per-assistant. Even when VAPI_WEBHOOK_SECRET is set, the rendered
    assistant JSON must not include server.secret — that would create a
    second source of truth for the secret and break the single-rotation
    contract. Paired with the comment in agent_config_service.py."""
    from app.core.config import settings

    orig_url, orig_secret = settings.webhook_url, settings.vapi_webhook_secret
    settings.webhook_url = "https://example.ngrok-free.dev"  # type: ignore[assignment]
    settings.vapi_webhook_secret = "abc-shared-secret"  # type: ignore[assignment]
    try:
        vapi_json = await _svc.render_vapi_assistant(str(BUSINESS_ID), db)
    finally:
        settings.webhook_url = orig_url  # type: ignore[assignment]
        settings.vapi_webhook_secret = orig_secret  # type: ignore[assignment]

    assert vapi_json["server"]["url"] == "https://example.ngrok-free.dev/api/v1/vapi/webhook"
    assert "secret" not in vapi_json["server"]


@pytest.mark.asyncio
async def test_render_vapi_search_tool_does_not_override_structured_service_data(
    db: AsyncSession, seeded: Business
) -> None:
    vapi_json = await _svc.render_vapi_assistant(str(BUSINESS_ID), db)
    tools_json = json.dumps(vapi_json["model"]["tools"])

    assert "Use results as supplemental context" in tools_json
    assert "service price ranges" in tools_json
    assert "take precedence if there is any conflict" in tools_json


@pytest.mark.asyncio
async def test_render_vapi_assistant_contains_prompt(db: AsyncSession, seeded: Business) -> None:
    """The Vapi system prompt should contain business name and service names."""
    vapi_json = await _svc.render_vapi_assistant(str(BUSINESS_ID), db)
    system_content = vapi_json["model"]["messages"][0]["content"]
    assert "Glow Med Spa" in system_content
    assert "HydraFacial" in system_content
    assert "Today's date:" not in system_content
    # VAPI Liquid date expression — resolved at call time, not a static date string
    assert 'Today is {{ "now" | date:' in system_content
    assert "get_availability" in system_content


@pytest.mark.asyncio
async def test_render_vapi_assistant_uses_agent_opening_message(
    db: AsyncSession, seeded: Business
) -> None:
    result = await db.execute(
        select(Agent).where(Agent.business_id == BUSINESS_ID, Agent.type == "concierge")
    )
    agent = result.scalar_one()
    agent.opening_message = "Welcome to Glow Med Spa. How can I help today?"
    await db.flush()

    vapi_json = await _svc.render_vapi_assistant(str(BUSINESS_ID), db)

    assert vapi_json["firstMessage"] == "Welcome to Glow Med Spa. How can I help today?"


@pytest.mark.asyncio
async def test_render_vapi_assistant_uses_default_opening_message(
    db: AsyncSession, seeded: Business
) -> None:
    vapi_json = await _svc.render_vapi_assistant(str(BUSINESS_ID), db)

    assert vapi_json["firstMessage"] == "Hi, you've reached Glow Med Spa. How can I help you today?"


@pytest.mark.asyncio
async def test_render_vapi_assistant_when_concierge_disabled(
    db: AsyncSession, seeded: Business
) -> None:
    result = await db.execute(
        select(Agent).where(Agent.business_id == BUSINESS_ID, Agent.type == "concierge")
    )
    agent = result.scalar_one()
    agent.voice_agent_enabled = False
    await db.flush()

    vapi_json = await _svc.render_vapi_assistant(str(BUSINESS_ID), db)

    assert "currently paused" in vapi_json["firstMessage"]
    assert vapi_json["model"]["tools"] == []
    assert vapi_json["metadata"]["voice_agent_enabled"] is False


@pytest.mark.asyncio
@respx.mock
async def test_deploy_to_vapi_calls_post_api(db: AsyncSession, seeded: Business) -> None:
    """deploy_to_vapi POSTs to Vapi API and stores the returned assistant_id."""
    import os

    os.environ.setdefault("VAPI_API_KEY", "test-key")

    # Mock the Vapi POST endpoint.
    respx.post("https://api.vapi.ai/assistant").mock(
        return_value=httpx.Response(201, json={"id": "asst_test123", "name": "test"})
    )

    from app.core.config import settings

    original_key = settings.vapi_api_key
    settings.vapi_api_key = "test-key"  # type: ignore[assignment]

    try:
        result = await _svc.deploy_to_vapi(str(BUSINESS_ID), db)
    finally:
        settings.vapi_api_key = original_key  # type: ignore[assignment]

    assert result.vapi_assistant_id == "asst_test123"
    assert result.deployed_at


@pytest.mark.asyncio
async def test_render_prompt_graceful_with_no_services(db: AsyncSession) -> None:
    """System prompt renders even when the business has no catalog items."""
    biz_id = uuid.uuid4()
    db.add(
        Business(
            id=biz_id,
            name="Empty Biz",
            timezone="UTC",
            vertical="test",
            plan="pilot",
        )
    )
    await db.flush()

    prompt = await _svc.render_system_prompt(str(biz_id), db)
    assert "Empty Biz" in prompt
    # Should still render a complete prompt (no crash).
    assert len(prompt) > 50


@pytest.mark.asyncio
async def test_booking_link_mode_grounds_real_url_in_prompt(db: AsyncSession) -> None:
    """booking_link mode must inject the owner's actual URL into the web-chat
    prompt so the agent copies it verbatim instead of hallucinating a placeholder
    like example.com (regression: the model was inventing booking links)."""
    biz_id = uuid.uuid4()
    db.add(
        Business(
            id=biz_id,
            name="Mike's HVAC",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="standard",
            settings_json={
                "booking_mode": "booking_link",
                "booking_link_url": "https://calendly.com/mikes-hvac/repair",
            },
        )
    )
    await db.flush()

    prompt = await _svc.render_system_prompt(str(biz_id), db)
    # The real URL is present and grounded for the agent to copy.
    assert "https://calendly.com/mikes-hvac/repair" in prompt
    # And the prompt explicitly warns against inventing a placeholder.
    assert "example.com" in prompt
    # booking_link customers self-schedule on the link, so the agent must NOT
    # ask for a preferred time (regression: it was asking "when would you prefer?").
    assert "Preferred appointment day and time window" not in prompt
    assert "Do NOT ask for a preferred time" in prompt
    # Regression (eval finding F7): the tools section told web chat to get the
    # link from send_booking_link while the chat rules said to paste it, and the
    # judge marked gpt-4o down whichever it picked. Web chat now has one path:
    # paste the grounded URL (create_lead records booking_link_shared).
    assert "In this chat you don't need this tool" in prompt
    assert "In this chat the tool returns the link" not in prompt
    # The chat rule used to say "no need to ask for a phone number" while the
    # mode rules said "Either way, call create_lead" (which needs one), so the
    # agent shared the link and left no lead. Share, then ask.
    assert "ask for their name and best phone number so the team has their request" in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("business_phone", "expect_contact_section"),
    [("+14254509500", True), (None, False)],
    ids=["phone-on-file", "no-phone"],
)
async def test_render_system_prompt_grounds_contact_phone(
    db: AsyncSession, seeded: Business, business_phone: str | None, expect_contact_section: bool
) -> None:
    # Regression: with no phone in the prompt, the model invented an office
    # number when a chat customer asked how to call the business.
    seeded.business_phone = business_phone
    await db.flush()

    prompt = await _svc.render_system_prompt(str(BUSINESS_ID), db)

    assert ("# Contact" in prompt) is expect_contact_section
    if business_phone:
        assert f"Phone: {business_phone}" in prompt
    assert "Never make up phone numbers" in prompt


@pytest.mark.parametrize(
    ("stored_hours", "expected_text"),
    [
        (
            {
                "sunday": {"open": "10:00", "close": "16:00"},
                "monday": {"open": "09:00", "close": "17:00"},
                "saturday": {"open": "09:00", "close": "13:00"},
            },
            "Monday: 09:00–17:00\nSaturday: 09:00–13:00\nSunday: 10:00–16:00",
        ),
        (
            {"Mon–Sat": {"open": "10:00 AM", "close": "7:00 PM"}, "Friday": "By appointment"},
            "Friday: By appointment\nMon–Sat: 10:00 AM–7:00 PM",
        ),
        (
            {"tuesday": {"open": "08:00", "close": "18:00"}},
            "Tuesday: 08:00–18:00",
        ),
    ],
    ids=["sunday-stored-first", "free-form-label-after-weekdays", "single-day"],
)
def test_hours_text_lists_weekdays_in_calendar_order(
    stored_hours: dict[str, object], expected_text: str
) -> None:
    # Regression: JSONB returns keys in its own order, so the prompt listed
    # Sunday before Monday.
    assert _svc._hours_text({"hours": stored_hours}) == expected_text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("booking_mode", "provider_names", "expected_names"),
    [
        ("calendar", ["Dr. Gina Gu", "Dr. Edward Im"], ["Dr. Edward Im", "Dr. Gina Gu"]),
        ("calendar", [], []),
        ("none", ["Dr. Edward Im"], []),
        ("preferred_time", ["Dr. Edward Im"], []),
    ],
    ids=["calendar-lists-sorted", "calendar-no-providers", "none-mode", "preferred-time-mode"],
)
async def test_render_system_prompt_lists_bookable_providers(
    db: AsyncSession,
    booking_mode: str,
    provider_names: list[str],
    expected_names: list[str],
) -> None:
    # Regression: "which dentists can I book with?" got a vague answer because
    # the prompt never named the providers get_availability books with.
    biz_id = uuid.uuid4()
    db.add(
        Business(
            id=biz_id,
            name="Sunrise Dental of Bellevue",
            timezone="America/Los_Angeles",
            vertical="dental",
            plan="pilot",
            settings_json={"booking_mode": booking_mode},
        )
    )
    for name in provider_names:
        db.add(Provider(business_id=biz_id, name=name, skills_json={}))
    await db.flush()

    prompt = await _svc.render_system_prompt(str(biz_id), db)

    assert ("# Team members you can book with" in prompt) is bool(expected_names)
    listed = re.findall(r"^- (Dr\. .+)$", prompt, flags=re.MULTILINE)
    assert listed == expected_names


@pytest.mark.asyncio
async def test_render_vapi_get_availability_accepts_optional_provider_name(
    db: AsyncSession, seeded: Business, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Voice callers ask for a specific person too; the Vapi schema must expose
    # the same optional filter the chat tool has.
    from app.core.config import settings

    monkeypatch.setattr(settings, "webhook_url", "https://example.ngrok-free.dev")
    vapi_json = await _svc.render_vapi_assistant(str(BUSINESS_ID), db)

    availability_tool = next(
        tool["function"]
        for tool in vapi_json["model"]["tools"]
        if tool.get("function", {}).get("name") == "get_availability"
    )
    assert "provider_name" in availability_tool["parameters"]["properties"]
    assert "provider_name" not in availability_tool["parameters"]["required"]


@pytest.mark.asyncio
async def test_render_vapi_assistant_transcriber_knows_business_vocabulary(
    db: AsyncSession, seeded: Business
) -> None:
    """Regression (2026-10-02): nova-2 misheard provider names and short
    service answers on a live call, and cut the caller off at a pause before
    the name. The transcriber is nova-3 with keyterms from the business's own
    providers and services, and turn-taking uses smart endpointing."""
    db.add(Provider(business_id=BUSINESS_ID, name="Maya Chen, LME", skills_json={}))
    await db.flush()

    vapi_json = await _svc.render_vapi_assistant(str(BUSINESS_ID), db)

    transcriber = vapi_json["transcriber"]
    assert transcriber["model"] == "nova-3"
    assert transcriber["keyterm"][:2] == ["Glow Med Spa", "Maya Chen"]
    assert {"botox", "consultation", "hydrafacial"} <= set(transcriber["keyterm"])
    assert "keywords" not in transcriber  # nova-2 only; nova-3 rejects it
    assert vapi_json["startSpeakingPlan"] == {"smartEndpointingPlan": {"provider": "livekit"}}
