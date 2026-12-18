"""A service's price note ("diagnostic visit only; parts and labor quoted on site").

Why it exists: the agent's instructions listed "Furnace Repair: $129" and nothing about
what that covers, so it quoted a visit fee as the price of the whole repair (3 of 9 Test
Lab chats, 2026-12-17). Scenario: a heating company whose repair price is only a visit fee
and whose tune-up price is the full price.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.config import AgentConfigService
from app.core.auth import AuthUser, get_current_user
from app.core.database import get_db
from app.main import app
from app.models import Business, ServiceCatalogItem

pytestmark = pytest.mark.asyncio

# UUIDs carry hex letters on purpose: aiosqlite reads all-digit ones as floats.
BUSINESS_ID = uuid.UUID("feec0001-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
OWNER_ID = uuid.UUID("feec0002-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
REPAIR_ID = uuid.UUID("feec0003-cccc-4ccc-8ccc-cccccccccccc")
NOTE = "diagnostic visit only; parts and labor quoted on site"
# The instruction to always say the note with the price.
RULE = "Never give that price on its own."


@pytest_asyncio.fixture
async def repair(db: AsyncSession) -> ServiceCatalogItem:
    """Seed the heating company; returns its repair service, which has no note yet."""
    db.add(
        Business(
            id=BUSINESS_ID,
            name="Cascade Comfort",
            timezone="America/Los_Angeles",
            vertical="hvac",
            plan="standard",
            settings_json={"booking_mode": "calendar"},
        )
    )
    service = ServiceCatalogItem(
        id=REPAIR_ID,
        business_id=BUSINESS_ID,
        name="Furnace Repair",
        duration_min=90,
        price_range_min=129,
        price_range_max=129,
    )
    tune_up = ServiceCatalogItem(
        id=uuid.uuid4(),
        business_id=BUSINESS_ID,
        name="Seasonal Tune-Up",
        duration_min=60,
        price_range_min=89,
        price_range_max=89,
    )
    db.add_all([service, tune_up])
    await db.flush()
    return service


async def _service_lines(db: AsyncSession, for_vapi: bool = False) -> tuple[str, dict[str, str]]:
    """The whole prompt, and its service list as service name → what is said about it.

    Split on the bullets rather than on lines: the template currently runs the services
    together on one line (docs/BACKLOG.md, "The agent's service list is one long line").
    """
    prompt = await AgentConfigService().render_system_prompt(
        str(BUSINESS_ID), db, for_vapi=for_vapi
    )
    listed = prompt.split("# Services offered\n")[1].split("\n")[0]
    entries = [f"- **{entry}" for entry in listed.split("- **")[1:]]
    return prompt, {entry.split("**")[1]: entry for entry in entries}


# ── What the agent reads ─────────────────────────────────────────────────────


@pytest.mark.parametrize("booking_mode", ["none", "preferred_time", "booking_link", "calendar"])
@pytest.mark.parametrize("for_vapi", [True, False], ids=["phone", "chat"])
async def test_prompt_shows_the_note_with_its_price(
    db: AsyncSession, repair: ServiceCatalogItem, booking_mode: str, for_vapi: bool
) -> None:
    """Regression: on phone and chat in every booking mode, the repair's line carries its
    note right after the price, and the agent is told to always say the two together. The
    tune-up, which has no note, is listed as before."""
    business = await db.get(Business, BUSINESS_ID)
    assert business is not None
    business.settings_json = {
        "booking_mode": booking_mode,
        "booking_link_url": "https://cal.com/example",
    }
    repair.price_note = NOTE
    await db.flush()

    prompt, services = await _service_lines(db, for_vapi)

    assert services["Furnace Repair"] == f"- **Furnace Repair**: $129–$129 ({NOTE}), approx 90 min"
    assert services["Seasonal Tune-Up"] == "- **Seasonal Tune-Up**: $89–$89, approx 60 min"
    assert RULE in prompt


async def test_prompt_shows_a_note_without_a_price(
    db: AsyncSession, repair: ServiceCatalogItem
) -> None:
    """A service with a note but no price ("quoted on site") still shows the note."""
    repair.price_range_min = repair.price_range_max = None
    repair.price_note = "quoted on site"
    await db.flush()
    _, services = await _service_lines(db)
    assert services["Furnace Repair"] == "- **Furnace Repair** (quoted on site), approx 90 min"


async def test_prompt_without_notes_has_no_rule(
    db: AsyncSession, repair: ServiceCatalogItem
) -> None:
    """With no notes the rule is left out, so businesses that never write one get the same
    instructions as before the field existed."""
    prompt, services = await _service_lines(db)
    assert services["Furnace Repair"] == "- **Furnace Repair**: $129–$129, approx 90 min"
    assert RULE not in prompt


# ── Settings API ─────────────────────────────────────────────────────────────


@pytest_asyncio.fixture
async def owner_client(db: AsyncSession, repair: ServiceCatalogItem) -> AsyncIterator[AsyncClient]:
    """HTTP client signed in as the company's owner, sharing the test session."""

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        yield db

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = lambda: AuthUser(
        id=OWNER_ID, email="owner@example.com", business_id=BUSINESS_ID, role="owner"
    )
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize(
    ("sent", "saved"),
    [
        pytest.param(NOTE, NOTE, id="plain"),
        pytest.param("  visit fee \n parts extra ", "visit fee parts extra", id="put-on-one-line"),
        pytest.param("x" * 200, "x" * 200, id="longest-allowed"),
        pytest.param("", None, id="empty-clears"),
        pytest.param("  \n ", None, id="blank-clears"),
        pytest.param(None, None, id="null-clears"),
    ],
)
async def test_owner_edits_the_note(
    db: AsyncSession,
    owner_client: AsyncClient,
    repair: ServiceCatalogItem,
    sent: str | None,
    saved: str | None,
) -> None:
    """PATCH saves the note on one line; blank or null removes the one that was there. The
    services list returns what was saved."""
    repair.price_note = "an older note"
    await db.flush()
    response = await owner_client.patch(f"/api/v1/services/{REPAIR_ID}", json={"price_note": sent})
    assert response.status_code == 200, response.text
    assert response.json()["price_note"] == saved
    listed = {s["name"]: s for s in (await owner_client.get("/api/v1/services")).json()}
    assert listed["Furnace Repair"]["price_note"] == saved


async def test_editing_something_else_keeps_the_note(
    db: AsyncSession, owner_client: AsyncClient, repair: ServiceCatalogItem
) -> None:
    """PATCH with only a new duration leaves the note as it was."""
    repair.price_note = NOTE
    await db.flush()
    response = await owner_client.patch(f"/api/v1/services/{REPAIR_ID}", json={"duration_min": 60})
    assert response.json()["price_note"] == NOTE


async def test_note_over_200_characters_is_refused(owner_client: AsyncClient) -> None:
    """201 characters gives a 422 rather than a database error."""
    response = await owner_client.patch(
        f"/api/v1/services/{REPAIR_ID}", json={"price_note": "x" * 201}
    )
    assert response.status_code == 422


async def test_new_service_with_and_without_a_note(owner_client: AsyncClient) -> None:
    """POST stores the note; a service sent without one gets null."""
    noted = await owner_client.post(
        "/api/v1/services", json={"name": "AC Repair", "price_note": NOTE}
    )
    plain = await owner_client.post("/api/v1/services", json={"name": "Filter Change"})
    assert noted.status_code == 201, noted.text
    assert noted.json()["price_note"] == NOTE
    assert plain.json()["price_note"] is None
