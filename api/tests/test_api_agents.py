"""Endpoint tests for /api/v1/agents."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio
import respx
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.main import app
from app.models import Agent, Business, ToolLog

BUSINESS_ID = "22222222-2222-2222-2222-222222222222"


@pytest_asyncio.fixture
async def seed_business_with_agents(db: AsyncSession) -> Business:
    biz = Business(
        id=uuid.UUID(BUSINESS_ID),
        name="Mike's HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
    )
    db.add(biz)
    for agent_type in ("concierge", "qualification", "booking", "followup"):
        db.add(
            Agent(
                business_id=uuid.UUID(BUSINESS_ID),
                type=agent_type,
                tone="friendly_concise",
                voice_agent_enabled=True,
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


@pytest.mark.asyncio
async def test_list_agents(client: AsyncClient, seed_business_with_agents: Business) -> None:
    resp = await client.get("/api/v1/agents")
    assert resp.status_code == 200
    agents = resp.json()
    assert len(agents) == 4
    types = {a["type"] for a in agents}
    assert types == {"concierge", "qualification", "booking", "followup"}


@pytest.mark.asyncio
async def test_get_agent(client: AsyncClient, seed_business_with_agents: Business, db: AsyncSession) -> None:
    from sqlalchemy import select
    result = await db.execute(
        select(Agent).where(
            Agent.business_id == uuid.UUID(BUSINESS_ID),
            Agent.type == "concierge",
        )
    )
    agent = result.scalar_one()

    resp = await client.get(f"/api/v1/agents/{agent.id}")
    assert resp.status_code == 200
    assert resp.json()["type"] == "concierge"


@pytest.mark.asyncio
async def test_update_agent_instructions(
    client: AsyncClient, seed_business_with_agents: Business, db: AsyncSession
) -> None:
    from sqlalchemy import select
    result = await db.execute(
        select(Agent).where(
            Agent.business_id == uuid.UUID(BUSINESS_ID),
            Agent.type == "concierge",
        )
    )
    agent = result.scalar_one()

    resp = await client.patch(
        f"/api/v1/agents/{agent.id}",
        json={"instructions": "Always mention our 10% new customer discount."},
    )
    assert resp.status_code == 200
    assert "discount" in resp.json()["instructions"]


@pytest.mark.asyncio
async def test_update_agent_tone(
    client: AsyncClient, seed_business_with_agents: Business, db: AsyncSession
) -> None:
    from sqlalchemy import select
    result = await db.execute(
        select(Agent).where(
            Agent.business_id == uuid.UUID(BUSINESS_ID),
            Agent.type == "concierge",
        )
    )
    agent = result.scalar_one()

    resp = await client.patch(f"/api/v1/agents/{agent.id}", json={"tone": "professional"})
    assert resp.status_code == 200
    assert resp.json()["tone"] == "professional"


@pytest.mark.asyncio
async def test_update_agent_opening_message(
    client: AsyncClient, seed_business_with_agents: Business, db: AsyncSession
) -> None:
    from sqlalchemy import select
    result = await db.execute(
        select(Agent).where(
            Agent.business_id == uuid.UUID(BUSINESS_ID),
            Agent.type == "concierge",
        )
    )
    agent = result.scalar_one()

    resp = await client.patch(
        f"/api/v1/agents/{agent.id}",
        json={"opening_message": "Thanks for calling Mike's HVAC. How can I help?"},
    )
    assert resp.status_code == 200
    assert resp.json()["opening_message"] == "Thanks for calling Mike's HVAC. How can I help?"


@pytest.mark.asyncio
async def test_get_agent_wrong_business(
    client: AsyncClient, db: AsyncSession
) -> None:
    """A random agent_id that doesn't belong to the dev business returns 404."""
    resp = await client.get(f"/api/v1/agents/{uuid.uuid4()}")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_preview_system_prompt(
    client: AsyncClient, seed_business_with_agents: Business
) -> None:
    resp = await client.get("/api/v1/agents/preview/system-prompt")
    assert resp.status_code == 200
    prompt = resp.json()["system_prompt"]
    assert "Mike's HVAC" in prompt
    assert len(prompt) > 100


@pytest.mark.asyncio
async def test_preview_vapi_assistant(
    client: AsyncClient, seed_business_with_agents: Business
) -> None:
    resp = await client.get("/api/v1/agents/preview/vapi-assistant")
    assert resp.status_code == 200
    data = resp.json()
    assert data["model"]["provider"] in ("anthropic", "openai")
    assert "firstMessage" in data


# ── /provision-phone ─────────────────────────────────────────────────────────
# The buying/importing logic is covered in test_phone_numbers.py; these tests
# pin the endpoint's contract: what returns early, how each failure maps to an
# HTTP status, and the audit row for a purchase. "Provisioned" needs all three
# of number, Vapi id and Twilio sid — a display-only placeholder must not count
# (lesson L5), and a legacy free Vapi number is returned, never swapped by a click.

TWILIO_ACCOUNT = "ACtest"
TWILIO_NUMBERS = f"https://api.twilio.com/2010-04-01/Accounts/{TWILIO_ACCOUNT}"


@pytest.fixture
def phone_creds(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import settings as app_settings

    monkeypatch.setattr(app_settings, "twilio_account_sid", TWILIO_ACCOUNT)
    monkeypatch.setattr(app_settings, "twilio_auth_token", "tw-token")
    monkeypatch.setattr(app_settings, "vapi_api_key", "vapi-key")


async def _set_settings(db: AsyncSession, business: Business, **values: str) -> None:
    # Pre-set vapi_assistant_id so the endpoint skips the deploy step — these
    # tests are scoped to the phone-provision path only.
    business.settings_json = {
        **(business.settings_json or {}),
        "vapi_assistant_id": "asst-already-deployed",
        **values,
    }
    await db.flush()


def _stub_purchase(available: list[str]) -> respx.Route:
    """Twilio inventory + purchase + Vapi import for a first-time line. Returns the buy route."""
    respx.get(f"{TWILIO_NUMBERS}/IncomingPhoneNumbers.json").mock(
        return_value=httpx.Response(200, json={"incoming_phone_numbers": []})
    )
    respx.get(f"{TWILIO_NUMBERS}/AvailablePhoneNumbers/US/Local.json").mock(
        return_value=httpx.Response(
            200, json={"available_phone_numbers": [{"phone_number": n} for n in available]}
        )
    )
    buy = respx.post(f"{TWILIO_NUMBERS}/IncomingPhoneNumbers.json").mock(
        return_value=httpx.Response(201, json={"sid": "PNnew", "phone_number": "+14255550111"})
    )
    respx.get("https://api.vapi.ai/phone-number").mock(return_value=httpx.Response(200, json=[]))
    respx.post("https://api.vapi.ai/phone-number").mock(
        return_value=httpx.Response(201, json={"id": "vapi-new"})
    )
    return buy


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "existing",
    [
        {
            "vapi_phone_number": "+14255550555",
            "vapi_phone_number_id": "vapi-1",
            "twilio_phone_number_sid": "PN1",
        },
        {"vapi_phone_number": "+14258328394", "vapi_phone_number_id": "vapi-free"},
    ],
    ids=["twilio-backed", "legacy-free-vapi"],
)
async def test_provision_phone_returns_existing_line_without_calls(
    client: AsyncClient,
    seed_business_with_agents: Business,
    db: AsyncSession,
    existing: dict[str, str],
) -> None:
    """A business with a Twilio-backed line, or still on a free Vapi number, gets its
    current number back and nothing is bought (respx-less httpx would fail on any call)."""
    await _set_settings(db, seed_business_with_agents, **existing)

    resp = await client.post("/api/v1/agents/provision-phone")

    assert resp.status_code == 200
    assert resp.json() == {"phone_number": existing["vapi_phone_number"]}


@pytest.mark.asyncio
@respx.mock
async def test_provision_phone_buys_when_only_a_stale_placeholder_exists(
    client: AsyncClient,
    seed_business_with_agents: Business,
    db: AsyncSession,
    phone_creds: None,
) -> None:
    """A display-only "(206) 828 9680" with no ids is not a line: the endpoint buys a 425
    number, saves all three keys, and writes a phone_number_provision audit row."""
    await _set_settings(db, seed_business_with_agents, vapi_phone_number="(206) 828 9680")
    buy = _stub_purchase(["+14255550111"])

    resp = await client.post("/api/v1/agents/provision-phone", json={"area_code": "425"})

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"phone_number": "+14255550111"}
    assert buy.called
    await db.refresh(seed_business_with_agents)
    saved = seed_business_with_agents.settings_json
    assert saved["vapi_phone_number"] == "+14255550111"
    assert saved["vapi_phone_number_id"] == "vapi-new"
    assert saved["twilio_phone_number_sid"] == "PNnew"
    audit = (
        await db.execute(select(ToolLog).where(ToolLog.tool_name == "phone_number_provision"))
    ).scalar_one()
    assert audit.output_json == {"phone_number": "+14255550111", "twilio_phone_number_sid": "PNnew"}


@pytest.mark.asyncio
@respx.mock
async def test_provision_phone_409_when_no_number_in_area(
    client: AsyncClient,
    seed_business_with_agents: Business,
    db: AsyncSession,
    phone_creds: None,
) -> None:
    """Area code 907 has no inventory and the business has no phone to search near: 409
    with a message the owner can act on; nothing bought."""
    await _set_settings(db, seed_business_with_agents)
    buy = _stub_purchase([])

    resp = await client.post("/api/v1/agents/provision-phone", json={"area_code": "907"})

    assert resp.status_code == 409
    assert "area code 907" in resp.json()["detail"]
    assert not buy.called


@pytest.mark.asyncio
@respx.mock
async def test_provision_phone_502_when_vapi_refuses(
    client: AsyncClient,
    seed_business_with_agents: Business,
    db: AsyncSession,
    phone_creds: None,
) -> None:
    """Vapi rejects the import: 502 naming Vapi, and no number is saved on the business."""
    await _set_settings(db, seed_business_with_agents)
    _stub_purchase(["+14255550111"])
    respx.post("https://api.vapi.ai/phone-number").mock(
        return_value=httpx.Response(400, json={"message": "Twilio credentials invalid"})
    )

    resp = await client.post("/api/v1/agents/provision-phone", json={"area_code": "425"})

    assert resp.status_code == 502
    assert resp.json()["detail"].startswith("Vapi error 400")
    assert "vapi_phone_number" not in seed_business_with_agents.settings_json


@pytest.mark.asyncio
async def test_provision_phone_400_when_twilio_not_configured(
    client: AsyncClient,
    seed_business_with_agents: Business,
    db: AsyncSession,
    phone_creds: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TWILIO_ACCOUNT_SID unset: 400 naming the missing variable, no calls made."""
    from app.core.config import settings as app_settings

    monkeypatch.setattr(app_settings, "twilio_account_sid", None)
    await _set_settings(db, seed_business_with_agents)

    resp = await client.post("/api/v1/agents/provision-phone")

    assert resp.status_code == 400
    assert "TWILIO_ACCOUNT_SID" in resp.json()["detail"]


@pytest.mark.asyncio
@pytest.mark.parametrize("area_code", ["42", "4255", "abc", "+1425"], ids=["short", "long", "letters", "e164-prefix"])
async def test_provision_phone_rejects_malformed_area_code(
    client: AsyncClient, seed_business_with_agents: Business, area_code: str
) -> None:
    """Anything but exactly three digits is a 422 before any provider is called."""
    resp = await client.post("/api/v1/agents/provision-phone", json={"area_code": area_code})

    assert resp.status_code == 422
