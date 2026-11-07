"""Business AI phone lines: buy a number in Twilio, import it into Vapi, release it.

Every business's AI line is a local number we own in the Avansa Front Office
Twilio subaccount (the same `TWILIO_ACCOUNT_SID` / `TWILIO_AUTH_TOKEN` that
send SMS). Vapi only answers it: we import the number into Vapi with
`provider: "twilio"` and link the business's assistant. We don't use free Vapi
numbers because they can't be ported out (a business couldn't keep a number it
has printed on its cards), can't place outbound calls or texts (V1.5 missed-call
text-back needs that), and are capped at a handful per Vapi org. See
docs/ARCHITECTURE.md §9 "Business phone numbers live in Twilio".

A line is fully provisioned only when `settings_json` holds all three of
`vapi_phone_number` (E.164), `vapi_phone_number_id` (Vapi's id) and
`twilio_phone_number_sid` (Twilio's `PN…` sid) — see `is_fully_provisioned`.
Number + Vapi id without a Twilio sid is a legacy free Vapi number.

Retries never buy twice. Each Twilio number we buy is named
`Avansa <env> <business_id>` (e.g. `Avansa prod 2222…`), and Twilio is
checked for that name before buying, so a purchase whose DB write was lost
(crash, or a later step failing and the request rolling back) is found and
reused. On the Vapi side the number is looked up by
its digits before importing, so a lost import is adopted rather than repeated.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx
import structlog

from app.core.config import settings
from app.models import Business
from app.services.sms import normalize_e164

log = structlog.get_logger()

TWILIO_API_BASE = "https://api.twilio.com/2010-04-01"
VAPI_PHONE_NUMBER_URL = "https://api.vapi.ai/phone-number"

# How far from the business's own phone number to look when its area code has
# no numbers left. 50 miles keeps the line recognisably local (a Bellevue
# business gets a Seattle-area number, not one from another state).
NEARBY_SEARCH_RADIUS_MILES = 50
# Candidates fetched per search. A listed number can be bought by someone else
# before we buy it, so we keep a few to fall back on.
SEARCH_PAGE_SIZE = 5
# Twilio error code when a listed number was taken before our purchase landed.
TWILIO_NUMBER_UNAVAILABLE = 21422
# Twilio's 400 message when a NearNumber search can't locate the given number.
TWILIO_NO_GEODATA = "Geodata not available"
# Vapi's list endpoint pages at 100 by default; one page covers every number
# we'll own for a long while.
VAPI_LIST_LIMIT = 1000

# settings_json keys for a business's AI line.
NUMBER_KEY = "vapi_phone_number"  # E.164, e.g. "+14255550100"
VAPI_ID_KEY = "vapi_phone_number_id"  # Vapi phone-number id (uuid string)
TWILIO_SID_KEY = "twilio_phone_number_sid"  # Twilio IncomingPhoneNumber sid ("PN…")


class PhoneNumberError(Exception):
    """Base class for provisioning/release failures. `str(exc)` is safe to show an admin."""


class PhoneNumbersNotConfiguredError(PhoneNumberError):
    """Twilio or Vapi credentials are missing from the environment."""


class NoNumberAvailableError(PhoneNumberError):
    """Twilio has no local number in the area code or nearby."""


class ProviderRefusedError(PhoneNumberError):
    """Twilio or Vapi rejected a request (bad credentials, account limits, outage)."""

    def __init__(self, provider: str, status_code: int, body: str) -> None:
        self.provider = provider  # "twilio" | "vapi"
        self.status_code = status_code
        self.body = body
        super().__init__(f"{provider.capitalize()} error {status_code}: {body}")


@dataclass
class ProvisionResult:
    """Outcome of `provision_business_phone`."""

    phone_number: str  # E.164
    bought: bool  # True only when this call purchased a new Twilio number


def is_fully_provisioned(business_settings: dict[str, Any]) -> bool:
    """Whether the business has a complete Twilio-backed AI line.

    All three fields are written together by `provision_business_phone`, so
    checking only one would mistake a partial or legacy value for done (lesson
    L5: a seed once planted a display-only number that blocked provisioning).
    """
    return bool(
        business_settings.get(NUMBER_KEY)
        and business_settings.get(VAPI_ID_KEY)
        and business_settings.get(TWILIO_SID_KEY)
    )


def is_legacy_vapi_number(business_settings: dict[str, Any]) -> bool:
    """Whether the business still has a free Vapi number (no Twilio sid)."""
    return bool(
        business_settings.get(NUMBER_KEY)
        and business_settings.get(VAPI_ID_KEY)
        and not business_settings.get(TWILIO_SID_KEY)
    )


def twilio_friendly_name(business: Business) -> str:
    """The Twilio FriendlyName that ties a purchased number to its business.

    Unique per business and stable across retries, so it doubles as the
    "did we already buy one?" lookup key. It includes the environment because
    dev and prod share the Front Office subaccount and the seeded demo
    businesses have the same ids in both: without it, a prod retry would find
    and try to adopt the number bought for the dev copy of that business.
    """
    return f"Avansa {settings.env} {business.id}"


def area_code_of(phone: str | None) -> str | None:
    """Return the 3-digit US area code of a phone number in any format, or None.

    Accepts "(425) 555-0100", "425-555-0100", "+14255550100" or a bare "425".
    """
    if not phone:
        return None
    digits = "".join(ch for ch in phone if ch.isdigit())
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) in (3, 10):
        return digits[:3]
    return None


def _require_credentials() -> None:
    """Raise PhoneNumbersNotConfiguredError unless Twilio and Vapi creds are set."""
    missing = [
        name
        for name, value in (
            ("TWILIO_ACCOUNT_SID", settings.twilio_account_sid),
            ("TWILIO_AUTH_TOKEN", settings.twilio_auth_token),
            ("VAPI_API_KEY", settings.vapi_api_key),
        )
        if not value
    ]
    if missing:
        raise PhoneNumbersNotConfiguredError(f"{', '.join(missing)} not configured")


def _twilio_url(path: str) -> str:
    return f"{TWILIO_API_BASE}/Accounts/{settings.twilio_account_sid}{path}"


def _twilio_auth() -> tuple[str, str]:
    return (settings.twilio_account_sid or "", settings.twilio_auth_token or "")


def _vapi_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {settings.vapi_api_key}"}


def _twilio_error_code(resp: httpx.Response) -> int | None:
    try:
        return resp.json().get("code")
    except ValueError:
        return None


# ── Twilio ──────────────────────────────────────────────────────


async def _find_owned_twilio_number(
    client: httpx.AsyncClient, business: Business
) -> dict[str, Any] | None:
    """Return a number we already bought for this business (matched by FriendlyName), or None."""
    resp = await client.get(
        _twilio_url("/IncomingPhoneNumbers.json"),
        params={"FriendlyName": twilio_friendly_name(business)},
        auth=_twilio_auth(),
    )
    if not resp.is_success:
        raise ProviderRefusedError("twilio", resp.status_code, resp.text)
    numbers = resp.json().get("incoming_phone_numbers", [])
    return numbers[0] if numbers else None


async def _fetch_twilio_number(client: httpx.AsyncClient, sid: str) -> dict[str, Any] | None:
    """Fetch a Twilio number by sid; None when it no longer exists in our account."""
    resp = await client.get(_twilio_url(f"/IncomingPhoneNumbers/{sid}.json"), auth=_twilio_auth())
    if resp.status_code == 404:
        return None
    if not resp.is_success:
        raise ProviderRefusedError("twilio", resp.status_code, resp.text)
    return resp.json()


async def _search_available(client: httpx.AsyncClient, params: dict[str, str | int]) -> list[str]:
    """Search Twilio's US local inventory; return candidate E.164 numbers (maybe empty)."""
    resp = await client.get(
        _twilio_url("/AvailablePhoneNumbers/US/Local.json"),
        params={
            "VoiceEnabled": "true",
            "SmsEnabled": "true",
            "PageSize": SEARCH_PAGE_SIZE,
            **params,
        },
        auth=_twilio_auth(),
    )
    if not resp.is_success:
        raise ProviderRefusedError("twilio", resp.status_code, resp.text)
    return [n["phone_number"] for n in resp.json().get("available_phone_numbers", [])]


async def _buy_twilio_number(
    client: httpx.AsyncClient,
    business: Business,
    area_code: str | None,
) -> dict[str, Any]:
    """Buy a local number for the business: its area code first, then nearby.

    Search order: (1) `area_code`; (2) within NEARBY_SEARCH_RADIUS_MILES of the
    business's own phone number, which reaches neighbouring area codes. We never
    fall back to an arbitrary US number — a line from another state would look
    like spam to the business's customers, so failing loudly is better.

    Raises:
        NoNumberAvailableError: Nothing in the area code or nearby (or no area
            code and no business phone to search from).
        ProviderRefusedError: Twilio rejected a search or purchase.
    """
    tried: list[str] = []
    candidates: list[str] = []
    if area_code:
        tried.append(f"area code {area_code}")
        candidates = await _search_available(client, {"AreaCode": area_code})
    near = normalize_e164(business.business_phone or "")
    if not candidates and near:
        tried.append(f"within {NEARBY_SEARCH_RADIUS_MILES} miles of {near}")
        try:
            candidates = await _search_available(
                client, {"NearNumber": near, "Distance": NEARBY_SEARCH_RADIUS_MILES}
            )
        except ProviderRefusedError as exc:
            # Twilio can't place some numbers on a map (VoIP, test numbers) and
            # answers 400 "Geodata not available". That means "can't search
            # nearby", not an outage, so it ends the same way as no results.
            if exc.status_code != 400 or TWILIO_NO_GEODATA not in exc.body:
                raise
            tried[-1] += " (Twilio has no location for that number)"
    if not candidates:
        if not tried:
            raise NoNumberAvailableError(
                "No area code to search: pass an area code or set the business phone number"
            )
        raise NoNumberAvailableError(
            f"No local numbers available ({'; '.join(tried)}). Try a different area code."
        )

    for candidate in candidates:
        resp = await client.post(
            _twilio_url("/IncomingPhoneNumbers.json"),
            data={"PhoneNumber": candidate, "FriendlyName": twilio_friendly_name(business)},
            auth=_twilio_auth(),
        )
        if resp.is_success:
            bought = resp.json()
            log.info(
                "phone_numbers.twilio_bought",
                business_id=str(business.id),
                phone=bought["phone_number"],
                sid=bought["sid"],
            )
            return bought
        if _twilio_error_code(resp) == TWILIO_NUMBER_UNAVAILABLE:
            continue  # sold to someone else since the search — try the next one
        raise ProviderRefusedError("twilio", resp.status_code, resp.text)
    raise NoNumberAvailableError(
        f"Every number found ({'; '.join(tried)}) was taken before purchase. Try again."
    )


async def _release_twilio_number(client: httpx.AsyncClient, sid: str) -> None:
    """Release a Twilio number so billing stops. Already-released (404) counts as done."""
    resp = await client.delete(
        _twilio_url(f"/IncomingPhoneNumbers/{sid}.json"), auth=_twilio_auth()
    )
    if resp.status_code == 404 or resp.is_success:
        return
    raise ProviderRefusedError("twilio", resp.status_code, resp.text)


# ── Vapi ────────────────────────────────────────────────────────


async def _find_vapi_number(client: httpx.AsyncClient, e164: str) -> dict[str, Any] | None:
    """Return the Vapi phone-number record for `e164`, or None if not imported."""
    resp = await client.get(
        VAPI_PHONE_NUMBER_URL, params={"limit": VAPI_LIST_LIMIT}, headers=_vapi_headers()
    )
    if not resp.is_success:
        raise ProviderRefusedError("vapi", resp.status_code, resp.text)
    return next((n for n in resp.json() if n.get("number") == e164), None)


async def _import_into_vapi(
    client: httpx.AsyncClient, business: Business, e164: str, assistant_id: str
) -> str:
    """Import (or adopt) the Twilio number in Vapi, linked to the assistant. Returns Vapi's id.

    `smsEnabled: False` stops Vapi from taking over the number's messaging
    webhook: these numbers don't text yet, and when they do (V1.5) inbound SMS
    must reach our own /sms/inbound so STOP replies are recorded.
    """
    existing = await _find_vapi_number(client, e164)
    if existing is not None:
        if existing.get("assistantId") != assistant_id:
            resp = await client.patch(
                f"{VAPI_PHONE_NUMBER_URL}/{existing['id']}",
                json={"assistantId": assistant_id},
                headers=_vapi_headers(),
            )
            if not resp.is_success:
                raise ProviderRefusedError("vapi", resp.status_code, resp.text)
        return existing["id"]

    resp = await client.post(
        VAPI_PHONE_NUMBER_URL,
        json={
            "provider": "twilio",
            "number": e164,
            "twilioAccountSid": settings.twilio_account_sid,
            "twilioAuthToken": settings.twilio_auth_token,
            "smsEnabled": False,
            "assistantId": assistant_id,
            "name": f"{business.name} AI Line",
        },
        headers=_vapi_headers(),
    )
    if not resp.is_success:
        raise ProviderRefusedError("vapi", resp.status_code, resp.text)
    return resp.json()["id"]


async def _delete_vapi_number(client: httpx.AsyncClient, vapi_id: str) -> None:
    """Remove a number from Vapi so it stops routing calls. Already-gone (404) counts as done."""
    resp = await client.delete(f"{VAPI_PHONE_NUMBER_URL}/{vapi_id}", headers=_vapi_headers())
    if resp.status_code == 404 or resp.is_success:
        return
    raise ProviderRefusedError("vapi", resp.status_code, resp.text)


# ── Public API ──────────────────────────────────────────────────


async def provision_business_phone(
    business: Business,
    *,
    assistant_id: str,
    area_code: str | None,
    client: httpx.AsyncClient,
    replace_legacy: bool = False,
) -> ProvisionResult:
    """Give the business a Twilio-backed AI line linked to its Vapi assistant.

    Steps, each safe to repeat: find or buy the Twilio number, import it into
    Vapi (or adopt an earlier import), write all three settings keys, and —
    when replacing a legacy free Vapi number — delete that old number last, so
    the business is never without a working line. Settings are updated on
    `business` in memory; the caller commits.

    Args:
        business: The business; a fully provisioned one returns at once.
        assistant_id: The business's Vapi assistant id (deploy it first).
        area_code: Preferred 3-digit US area code. Defaults to the area code
            of `business.business_phone`.
        client: HTTP client (one per request/script run).
        replace_legacy: Swap a legacy free Vapi number for a Twilio one. When
            False, a legacy number is returned as-is: changing a business's
            number is a deliberate migration, never a side effect of a click.

    Returns:
        The number, and whether this call bought it.

    Raises:
        PhoneNumbersNotConfiguredError: Twilio/Vapi credentials missing.
        NoNumberAvailableError: No local number in the area code or nearby.
        ProviderRefusedError: Twilio or Vapi rejected a request.
    """
    current = business.settings_json or {}
    if is_fully_provisioned(current):
        return ProvisionResult(phone_number=current[NUMBER_KEY], bought=False)
    legacy_vapi_id: str | None = None
    if is_legacy_vapi_number(current):
        if not replace_legacy:
            return ProvisionResult(phone_number=current[NUMBER_KEY], bought=False)
        legacy_vapi_id = current[VAPI_ID_KEY]
    _require_credentials()

    twilio_number: dict[str, Any] | None = None
    if current.get(TWILIO_SID_KEY):
        twilio_number = await _fetch_twilio_number(client, current[TWILIO_SID_KEY])
    if twilio_number is None:
        twilio_number = await _find_owned_twilio_number(client, business)
    bought = twilio_number is None
    if twilio_number is None:
        twilio_number = await _buy_twilio_number(
            client, business, area_code or area_code_of(business.business_phone)
        )

    e164: str = twilio_number["phone_number"]
    vapi_id = await _import_into_vapi(client, business, e164, assistant_id)

    business.settings_json = {
        **current,
        NUMBER_KEY: e164,
        VAPI_ID_KEY: vapi_id,
        TWILIO_SID_KEY: twilio_number["sid"],
    }
    if legacy_vapi_id and legacy_vapi_id != vapi_id:
        await _delete_vapi_number(client, legacy_vapi_id)
    log.info(
        "phone_numbers.provisioned",
        business_id=str(business.id),
        phone=e164,
        bought=bought,
        replaced_legacy_number=current.get(NUMBER_KEY) if legacy_vapi_id else None,
    )
    return ProvisionResult(phone_number=e164, bought=bought)


async def release_business_phone(business: Business, *, client: httpx.AsyncClient) -> str | None:
    """Release the business's AI line; the business keeps web chat and everything else.

    Order: delete the number in Vapi first (calls stop routing), then release it
    at Twilio (billing stops), then clear the three settings keys. Deleting in
    Vapi does not reliably release an imported Twilio number, so both happen.
    Each step treats "already gone" as done, so a failed release can be re-run.
    A legacy free Vapi number only has the Vapi step.

    Args:
        business: The business; settings are updated in memory, the caller commits.
        client: HTTP client.

    Returns:
        The released number (E.164), or None when the business had no line.

    Raises:
        PhoneNumbersNotConfiguredError: Credentials needed for a step are missing.
        ProviderRefusedError: Twilio or Vapi refused; the settings are left
            unchanged so the release can be retried.
    """
    current = business.settings_json or {}
    number = current.get(NUMBER_KEY)
    vapi_id = current.get(VAPI_ID_KEY)
    twilio_sid = current.get(TWILIO_SID_KEY)
    if not (vapi_id or twilio_sid):
        return None
    if vapi_id and not settings.vapi_api_key:
        raise PhoneNumbersNotConfiguredError("VAPI_API_KEY not configured")
    if twilio_sid and not (settings.twilio_account_sid and settings.twilio_auth_token):
        raise PhoneNumbersNotConfiguredError(
            "TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN not configured"
        )

    if vapi_id:
        await _delete_vapi_number(client, vapi_id)
    if twilio_sid:
        await _release_twilio_number(client, twilio_sid)

    business.settings_json = {
        k: v for k, v in current.items() if k not in (NUMBER_KEY, VAPI_ID_KEY, TWILIO_SID_KEY)
    }
    log.info("phone_numbers.released", business_id=str(business.id), phone=number)
    return number
