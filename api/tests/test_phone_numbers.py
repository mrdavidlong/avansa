"""Tests for app.services.phone_numbers — buying business AI lines in Twilio and importing them into Vapi.

Twilio and Vapi are mocked at the HTTP layer with respx, so each test asserts
the wire calls that matter: whether a number was bought (money), what Vapi was
told, and what was saved on the business.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest
import respx

from app.core.config import settings
from app.models import Business
from app.services import phone_numbers as pn

ACCOUNT = "ACtest"
TWILIO = f"{pn.TWILIO_API_BASE}/Accounts/{ACCOUNT}"
SEARCH_URL = f"{TWILIO}/AvailablePhoneNumbers/US/Local.json"
OWNED_URL = f"{TWILIO}/IncomingPhoneNumbers.json"
VAPI = pn.VAPI_PHONE_NUMBER_URL
BIZ_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")
ASSISTANT = "asst-1"


@pytest.fixture(autouse=True)
def creds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test runs with Twilio + Vapi configured unless it removes them."""
    monkeypatch.setattr(settings, "twilio_account_sid", ACCOUNT)
    monkeypatch.setattr(settings, "twilio_auth_token", "tw-token")
    monkeypatch.setattr(settings, "vapi_api_key", "vapi-key")
    monkeypatch.setattr(settings, "env", "dev")


@pytest.fixture
def mock() -> Iterator[respx.MockRouter]:
    # assert_all_mocked: any unmocked call fails the test, so "no purchase"
    # assertions can't be satisfied by a call slipping through to the network.
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        yield router


def make_business(
    settings_json: dict[str, Any] | None = None, business_phone: str | None = "(425) 555-0100"
) -> Business:
    return Business(
        id=BIZ_ID,
        name="Mike's HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="pilot",
        business_phone=business_phone,
        settings_json={"vapi_assistant_id": ASSISTANT, **(settings_json or {})},
    )


def search_by(results: dict[str, list[str]]) -> Callable[[httpx.Request], httpx.Response]:
    """Twilio search stub: key "AreaCode=425" or "NearNumber" → numbers returned."""

    def handler(request: httpx.Request) -> httpx.Response:
        params = request.url.params
        key = f"AreaCode={params['AreaCode']}" if "AreaCode" in params else "NearNumber"
        found = results.get(key, [])
        return httpx.Response(
            200, json={"available_phone_numbers": [{"phone_number": n} for n in found]}
        )

    return handler


def owned(numbers: list[dict[str, str]]) -> httpx.Response:
    return httpx.Response(200, json={"incoming_phone_numbers": numbers})


def stub_happy_path(
    mock: respx.MockRouter, *, area: dict[str, list[str]] | None = None
) -> dict[str, respx.Route]:
    """Nothing owned yet, inventory available, Vapi empty: the first-time purchase."""
    return {
        "search": mock.get(SEARCH_URL).mock(
            side_effect=search_by(area if area is not None else {"AreaCode=425": ["+14255550111"]})
        ),
        "lookup": mock.get(OWNED_URL).mock(return_value=owned([])),
        "buy": mock.post(OWNED_URL).mock(
            side_effect=lambda req: httpx.Response(
                201,
                json={
                    "sid": "PNnew",
                    "phone_number": dict(httpx.QueryParams(req.content.decode()))["PhoneNumber"],
                },
            )
        ),
        "vapi_list": mock.get(VAPI).mock(return_value=httpx.Response(200, json=[])),
        "vapi_import": mock.post(VAPI).mock(
            return_value=httpx.Response(201, json={"id": "vapi-new"})
        ),
    }


async def provision(
    business: Business, area_code: str | None = None, **kw: Any
) -> pn.ProvisionResult:
    async with httpx.AsyncClient() as client:
        return await pn.provision_business_phone(
            business, assistant_id=ASSISTANT, area_code=area_code, client=client, **kw
        )


async def release(business: Business) -> str | None:
    async with httpx.AsyncClient() as client:
        return await pn.release_business_phone(business, client=client)


# ── Buying ──────────────────────────────────────────────────────


async def test_first_purchase_buys_in_business_area_code_and_imports_into_vapi(
    mock: respx.MockRouter,
) -> None:
    """No line yet, business phone (425): buys a 425 number named after the business,
    imports it into Vapi as provider=twilio with SMS left alone, and saves all three keys."""
    routes = stub_happy_path(mock)
    business = make_business()

    result = await provision(business)

    assert result == pn.ProvisionResult(phone_number="+14255550111", bought=True)
    assert routes["search"].calls.last.request.url.params["AreaCode"] == "425"
    bought = dict(httpx.QueryParams(routes["buy"].calls.last.request.content.decode()))
    assert bought == {"PhoneNumber": "+14255550111", "FriendlyName": f"Avansa dev {BIZ_ID}"}
    sent = json.loads(routes["vapi_import"].calls.last.request.content)
    assert sent == {
        "provider": "twilio",
        "number": "+14255550111",
        "twilioAccountSid": ACCOUNT,
        "twilioAuthToken": "tw-token",
        "smsEnabled": False,
        "assistantId": ASSISTANT,
        "name": "Mike's HVAC AI Line",
    }
    assert business.settings_json == {
        "vapi_assistant_id": ASSISTANT,
        "vapi_phone_number": "+14255550111",
        "vapi_phone_number_id": "vapi-new",
        "twilio_phone_number_sid": "PNnew",
    }


async def test_requested_area_code_wins_over_business_phone(mock: respx.MockRouter) -> None:
    """Owner asks for 206 while the business phone is 425: the search uses 206."""
    routes = stub_happy_path(mock, area={"AreaCode=206": ["+12065550111"]})

    result = await provision(make_business(), area_code="206")

    assert result.phone_number == "+12065550111"
    assert routes["search"].calls.last.request.url.params["AreaCode"] == "206"


async def test_falls_back_to_numbers_near_the_business_phone(mock: respx.MockRouter) -> None:
    """425 is sold out: the second search is within 50 miles of the business phone (sent
    as E.164, not the stored "(425) 555-0100"), and buys from it."""
    routes = stub_happy_path(mock, area={"AreaCode=425": [], "NearNumber": ["+12065550199"]})

    result = await provision(make_business())

    assert result.phone_number == "+12065550199"
    near = routes["search"].calls.last.request.url.params
    assert near["NearNumber"] == "+14255550100"
    assert near["Distance"] == str(pn.NEARBY_SEARCH_RADIUS_MILES)


async def test_business_phone_twilio_cannot_locate_ends_as_no_number(
    mock: respx.MockRouter,
) -> None:
    """Regression: 425 sold out and Twilio answers the nearby search with 400 "Geodata not
    available" (a VoIP or test business phone). That's "no nearby numbers" — a 409 the owner
    can fix with another area code — not a provider outage; nothing is bought."""
    routes = stub_happy_path(mock, area={"AreaCode=425": []})

    def geodata_refusal(request: httpx.Request) -> httpx.Response:
        if "NearNumber" in request.url.params:
            return httpx.Response(
                400, json={"code": 400, "message": "Geodata not available for number: +14255550100"}
            )
        return httpx.Response(200, json={"available_phone_numbers": []})

    routes["search"].mock(side_effect=geodata_refusal)

    with pytest.raises(pn.NoNumberAvailableError, match="Twilio has no location for that number"):
        await provision(make_business())

    assert not routes["buy"].called


async def test_other_twilio_search_errors_still_raise(mock: respx.MockRouter) -> None:
    """Only the no-location 400 is softened: a 401 on the nearby search is still ProviderRefusedError."""
    routes = stub_happy_path(mock, area={"AreaCode=425": []})
    routes["search"].mock(
        side_effect=lambda req: (
            httpx.Response(401, json={"code": 20003, "message": "Authenticate"})
            if "NearNumber" in req.url.params
            else httpx.Response(200, json={"available_phone_numbers": []})
        )
    )

    with pytest.raises(pn.ProviderRefusedError):
        await provision(make_business())


async def test_no_number_in_area_code_or_nearby_raises_without_buying(
    mock: respx.MockRouter,
) -> None:
    """Both searches empty: NoNumberAvailableError naming what was tried; nothing bought, nothing saved."""
    routes = stub_happy_path(mock, area={})
    business = make_business()

    with pytest.raises(pn.NoNumberAvailableError, match="area code 425; within 50 miles"):
        await provision(business)

    assert not routes["buy"].called
    assert pn.NUMBER_KEY not in business.settings_json


async def test_no_area_code_and_no_business_phone_raises(mock: respx.MockRouter) -> None:
    """Nothing to search from: asks for an area code instead of buying a random US number."""
    routes = stub_happy_path(mock)

    with pytest.raises(pn.NoNumberAvailableError, match="pass an area code"):
        await provision(make_business(business_phone=None))

    assert not routes["search"].called
    assert not routes["buy"].called


async def test_number_taken_before_purchase_buys_the_next_candidate(mock: respx.MockRouter) -> None:
    """First listed number was sold in between (Twilio 21422): the second candidate is bought."""
    stub_happy_path(mock, area={"AreaCode=425": ["+14255550111", "+14255550222"]})
    buy = mock.post(OWNED_URL).mock(
        side_effect=[
            httpx.Response(
                400, json={"code": pn.TWILIO_NUMBER_UNAVAILABLE, "message": "not available"}
            ),
            httpx.Response(201, json={"sid": "PN2", "phone_number": "+14255550222"}),
        ]
    )

    result = await provision(make_business())

    assert result.phone_number == "+14255550222"
    assert buy.call_count == 2


# ── Never buying twice ──────────────────────────────────────────


async def test_retry_after_failure_reuses_number_already_bought(mock: respx.MockRouter) -> None:
    """A purchase whose DB write was rolled back: the retry finds it in Twilio by its
    FriendlyName, imports it, and does not buy again."""
    routes = stub_happy_path(mock)
    routes["lookup"].mock(return_value=owned([{"sid": "PNold", "phone_number": "+14255550333"}]))
    business = make_business()

    result = await provision(business)

    assert result == pn.ProvisionResult(phone_number="+14255550333", bought=False)
    assert routes["lookup"].calls.last.request.url.params["FriendlyName"] == f"Avansa dev {BIZ_ID}"
    assert not routes["search"].called
    assert not routes["buy"].called
    assert business.settings_json[pn.TWILIO_SID_KEY] == "PNold"


@pytest.mark.parametrize("env", ["dev", "prod"], ids=["dev-lookup", "prod-lookup"])
async def test_lookup_name_includes_environment(
    mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch, env: str
) -> None:
    """Dev and prod share the Twilio subaccount and the seeded business ids. Each environment
    looks up and buys under its own name ("Avansa dev <id>" / "Avansa prod <id>"), so prod never
    adopts the number bought for the dev copy of the same business (Vapi then refuses it as
    "already in use by another org")."""
    monkeypatch.setattr(settings, "env", env)
    routes = stub_happy_path(mock)

    await provision(make_business())

    expected = f"Avansa {env} {BIZ_ID}"
    assert routes["lookup"].calls.last.request.url.params["FriendlyName"] == expected
    bought = dict(httpx.QueryParams(routes["buy"].calls.last.request.content.decode()))
    assert bought["FriendlyName"] == expected


async def test_retry_with_saved_twilio_sid_fetches_it_instead_of_buying(
    mock: respx.MockRouter,
) -> None:
    """Twilio sid saved but Vapi import never finished: the saved number is fetched and imported."""
    routes = stub_happy_path(mock)
    fetch = mock.get(f"{TWILIO}/IncomingPhoneNumbers/PNsaved.json").mock(
        return_value=httpx.Response(200, json={"sid": "PNsaved", "phone_number": "+14255550444"})
    )

    result = await provision(make_business({pn.TWILIO_SID_KEY: "PNsaved"}))

    assert result == pn.ProvisionResult(phone_number="+14255550444", bought=False)
    assert fetch.called
    assert not routes["buy"].called


async def test_number_already_in_vapi_is_adopted_not_imported_again(mock: respx.MockRouter) -> None:
    """The Vapi import succeeded last time but wasn't saved: the existing Vapi record is
    reused and relinked to the assistant, with no second import."""
    routes = stub_happy_path(mock)
    routes["lookup"].mock(return_value=owned([{"sid": "PNold", "phone_number": "+14255550333"}]))
    routes["vapi_list"].mock(
        return_value=httpx.Response(
            200, json=[{"id": "vapi-old", "number": "+14255550333", "assistantId": None}]
        )
    )
    relink = mock.patch(f"{VAPI}/vapi-old").mock(return_value=httpx.Response(200, json={}))
    business = make_business()

    await provision(business)

    assert not routes["vapi_import"].called
    assert json.loads(relink.calls.last.request.content) == {"assistantId": ASSISTANT}
    assert business.settings_json[pn.VAPI_ID_KEY] == "vapi-old"


async def test_fully_provisioned_business_makes_no_calls(mock: respx.MockRouter) -> None:
    """Number, Vapi id and Twilio sid all present: returns the number without touching Twilio or Vapi."""
    business = make_business(
        {pn.NUMBER_KEY: "+14255550555", pn.VAPI_ID_KEY: "vapi-1", pn.TWILIO_SID_KEY: "PN1"}
    )

    result = await provision(business)

    assert result == pn.ProvisionResult(phone_number="+14255550555", bought=False)
    assert not mock.calls


# ── Twilio / Vapi refusing ──────────────────────────────────────


async def test_twilio_refusing_the_purchase_raises_provider_error(mock: respx.MockRouter) -> None:
    """Twilio rejects the buy (e.g. account suspended): ProviderRefusedError for twilio; Vapi untouched."""
    routes = stub_happy_path(mock)
    routes["buy"].mock(
        return_value=httpx.Response(401, json={"code": 20003, "message": "Authenticate"})
    )

    with pytest.raises(pn.ProviderRefusedError) as exc:
        await provision(make_business())

    assert exc.value.provider == "twilio"
    assert exc.value.status_code == 401
    assert not routes["vapi_import"].called


async def test_vapi_refusing_the_import_raises_and_saves_nothing(mock: respx.MockRouter) -> None:
    """Twilio sold us the number but Vapi rejects the import: ProviderRefusedError for vapi,
    and settings are unchanged (the retry finds the number by name, see above)."""
    routes = stub_happy_path(mock)
    routes["vapi_import"].mock(
        return_value=httpx.Response(400, json={"message": "bad credentials"})
    )
    business = make_business()

    with pytest.raises(pn.ProviderRefusedError) as exc:
        await provision(business)

    assert exc.value.provider == "vapi"
    assert business.settings_json == {"vapi_assistant_id": ASSISTANT}


@pytest.mark.parametrize("missing", ["twilio_account_sid", "twilio_auth_token", "vapi_api_key"])
async def test_missing_credentials_raise_not_configured(
    mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    """Any of the three credentials unset: PhoneNumbersNotConfiguredError, no HTTP calls."""
    monkeypatch.setattr(settings, missing, None)

    with pytest.raises(pn.PhoneNumbersNotConfiguredError, match=missing.upper()):
        await provision(make_business())

    assert not mock.calls


# ── Legacy free Vapi numbers ────────────────────────────────────

LEGACY = {pn.NUMBER_KEY: "+14258328394", pn.VAPI_ID_KEY: "vapi-free"}


async def test_legacy_free_vapi_number_is_left_alone_by_default(mock: respx.MockRouter) -> None:
    """A business on a free Vapi number gets that number back: changing it needs replace_legacy."""
    result = await provision(make_business(LEGACY))

    assert result == pn.ProvisionResult(phone_number="+14258328394", bought=False)
    assert not mock.calls


async def test_replace_legacy_links_new_number_before_deleting_free_one(
    mock: respx.MockRouter,
) -> None:
    """replace_legacy: buys + imports the Twilio number, then deletes the free Vapi number last."""
    routes = stub_happy_path(mock)
    delete_free = mock.delete(f"{VAPI}/vapi-free").mock(return_value=httpx.Response(200, json={}))
    business = make_business(LEGACY)

    result = await provision(business, replace_legacy=True)

    assert result == pn.ProvisionResult(phone_number="+14255550111", bought=True)
    order = [call.request for call in mock.calls]
    assert order.index(delete_free.calls.last.request) > order.index(
        routes["vapi_import"].calls.last.request
    )
    assert business.settings_json[pn.VAPI_ID_KEY] == "vapi-new"
    assert business.settings_json[pn.TWILIO_SID_KEY] == "PNnew"


# ── Release ─────────────────────────────────────────────────────

FULL = {pn.NUMBER_KEY: "+14255550111", pn.VAPI_ID_KEY: "vapi-1", pn.TWILIO_SID_KEY: "PN1"}


async def test_release_deletes_in_vapi_then_twilio_and_clears_only_phone_keys(
    mock: respx.MockRouter,
) -> None:
    """Vapi delete (calls stop) happens before the Twilio release (billing stops); the
    three phone keys are cleared and every other setting (assistant, web chat) is kept."""
    vapi_del = mock.delete(f"{VAPI}/vapi-1").mock(return_value=httpx.Response(200, json={}))
    tw_del = mock.delete(f"{TWILIO}/IncomingPhoneNumbers/PN1.json").mock(
        return_value=httpx.Response(204)
    )
    business = make_business({**FULL, "web_chat_enabled": True})

    released = await release(business)

    assert released == "+14255550111"
    assert [c.request for c in mock.calls] == [
        vapi_del.calls.last.request,
        tw_del.calls.last.request,
    ]
    assert business.settings_json == {"vapi_assistant_id": ASSISTANT, "web_chat_enabled": True}


async def test_release_treats_already_gone_as_done(mock: respx.MockRouter) -> None:
    """Both providers answer 404 (a re-run after a partial release): still succeeds and clears."""
    mock.delete(f"{VAPI}/vapi-1").mock(return_value=httpx.Response(404))
    mock.delete(f"{TWILIO}/IncomingPhoneNumbers/PN1.json").mock(return_value=httpx.Response(404))
    business = make_business(FULL)

    assert await release(business) == "+14255550111"
    assert pn.NUMBER_KEY not in business.settings_json


async def test_release_twilio_refusing_leaves_settings_for_retry(mock: respx.MockRouter) -> None:
    """Twilio fails the release: ProviderRefusedError, and the settings still name the number."""
    mock.delete(f"{VAPI}/vapi-1").mock(return_value=httpx.Response(200, json={}))
    mock.delete(f"{TWILIO}/IncomingPhoneNumbers/PN1.json").mock(
        return_value=httpx.Response(500, text="oops")
    )
    business = make_business(FULL)

    with pytest.raises(pn.ProviderRefusedError):
        await release(business)

    assert business.settings_json[pn.TWILIO_SID_KEY] == "PN1"


async def test_release_without_a_line_is_a_no_op(mock: respx.MockRouter) -> None:
    """Nothing provisioned: returns None and makes no calls."""
    assert await release(make_business()) is None
    assert not mock.calls


async def test_release_legacy_free_number_only_deletes_in_vapi(mock: respx.MockRouter) -> None:
    """A free Vapi number has nothing at Twilio: one Vapi delete, then cleared."""
    vapi_del = mock.delete(f"{VAPI}/vapi-free").mock(return_value=httpx.Response(200, json={}))
    business = make_business(LEGACY)

    assert await release(business) == "+14258328394"
    assert mock.calls.call_count == 1 and vapi_del.called


# ── Helpers ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("phone", "expected"),
    [
        ("(425) 555-0100", "425"),
        ("+14255550100", "425"),
        ("425-555-0100", "425"),
        ("206", "206"),
        ("555-0100", None),
        ("", None),
        (None, None),
    ],
    ids=["display", "e164", "dashed", "bare-area-code", "seven-digits", "empty", "none"],
)
def test_area_code_of(phone: str | None, expected: str | None) -> None:
    """Area code parsing from the formats business_phone is stored in; unusable input → None."""
    assert pn.area_code_of(phone) == expected


@pytest.mark.parametrize(
    ("business_settings", "full", "legacy"),
    [
        ({}, False, False),
        ({pn.NUMBER_KEY: "(206) 828 9680"}, False, False),
        (LEGACY, False, True),
        (FULL, True, False),
        ({pn.TWILIO_SID_KEY: "PN1"}, False, False),
    ],
    ids=["empty", "display-placeholder", "legacy-free-vapi", "twilio-backed", "sid-only-partial"],
)
def test_provisioned_shapes(business_settings: dict[str, str], full: bool, legacy: bool) -> None:
    """Only all three keys count as provisioned; number + Vapi id alone is a legacy free number;
    a display placeholder or partial write is neither (lesson L5)."""
    assert pn.is_fully_provisioned(business_settings) is full
    assert pn.is_legacy_vapi_number(business_settings) is legacy
