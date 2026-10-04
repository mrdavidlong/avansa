"""SMS-driven restaurant booking demo: text Avansa, Avansa calls the restaurant.

Flow:
  1. The user texts the demo number (Twilio → POST /demo/sms).
  2. Claude reads each text, merges what it learned into the sender's in-memory
     `BookingRequest`, and writes one short question for whatever is still missing.
  3. Once every field is collected, `place_call` dials the restaurant through
     the Vapi voice pipeline with a goal prompt built from the request.
  4. Vapi posts the end-of-call report (POST /demo/vapi/events). Claude extracts
     the outcome from the transcript, and the user gets a text with the result
     and, if booked, a Google Calendar add-event link.

State is in-process memory keyed by the sender's number, so it is lost on
restart and isn't shared across workers. That's fine for a single-process demo.
Nothing here touches the production inbound voice/SMS paths.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import httpx
import structlog
from anthropic import AsyncAnthropic

from app.agents.config.agent_config_service import _VAPI_VOICE_DEFAULTS
from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.services.sms import normalize_e164, send_sms

log = structlog.get_logger()

DEMO_TIMEZONE = ZoneInfo("America/Los_Angeles")
_VAPI_CALL_URL = "https://api.vapi.ai/call"
# Calendar block length for a booked table (no end time comes from the call).
_RESERVATION_DURATION = timedelta(hours=1, minutes=30)
# Hard cap on the outbound call so a stuck hold queue can't run up minutes.
_MAX_CALL_SECONDS = 300
_LLM_MAX_TOKENS = 1024


# ── State ───────────────────────────────────────────────────────


@dataclass
class BookingRequest:
    """One sender's in-progress reservation request, filled in over several texts."""

    restaurant_name: str | None = None
    restaurant_phone: str | None = None  # E.164
    party_size: int | None = None
    date: str | None = None  # ISO date, YYYY-MM-DD, America/Los_Angeles
    time: str | None = None  # 24h HH:MM, America/Los_Angeles
    flexibility: str | None = None  # user's own words, e.g. "±30 min", "none"
    reservation_name: str | None = None  # name the table is booked under


@dataclass
class Conversation:
    """In-memory SMS conversation with one sender."""

    request: BookingRequest = field(default_factory=BookingRequest)
    # SMS history as (role, text) pairs; role is "user" or "assistant".
    history: list[tuple[str, str]] = field(default_factory=list)
    # Vapi call id while a call is in flight, CALL_PENDING between "Calling..."
    # and Vapi accepting the call, None otherwise.
    active_call_id: str | None = None


# Sender's E.164 number → their conversation.
conversations: dict[str, Conversation] = {}
# Vapi call id → sender's E.164 number, so the end-of-call webhook finds the user.
call_senders: dict[str, str] = {}

# Fields that must all be filled before we place the call, in the order we ask
# for them. Values are how the planner prompt describes each missing field.
_REQUIRED_FIELDS: dict[str, str] = {
    "restaurant_phone": "the restaurant's phone number",
    "party_size": "party size",
    "date": "date",
    "time": "time",
    "flexibility": "how flexible the time is",
    "reservation_name": "the name for the reservation",
}

# Placeholder call id between the "Calling..." reply and Vapi returning a real id,
# so a text arriving in that window doesn't start a second call.
CALL_PENDING = "pending"

_RESET_WORDS = {"reset", "start over", "cancel", "restart"}


def missing_fields(request: BookingRequest) -> list[str]:
    """Return the required field names still empty on `request`, in ask order."""
    return [name for name in _REQUIRED_FIELDS if getattr(request, name) in (None, "")]


# ── Claude ──────────────────────────────────────────────────────


def _anthropic() -> AsyncAnthropic:
    if not settings.anthropic_api_key:
        raise RuntimeError("ANTHROPIC_API_KEY is required for the restaurant booking demo")
    return AsyncAnthropic(api_key=settings.anthropic_api_key)


async def _structured(system: str, messages: list[dict[str, Any]], schema: dict[str, Any]) -> dict:
    """Run one Claude turn constrained to `schema` (structured outputs); return the parsed JSON.

    Low effort keeps the SMS reply well inside Twilio's 15s webhook timeout.
    """
    resp = await _anthropic().messages.create(
        model=settings.demo_llm_model,
        max_tokens=_LLM_MAX_TOKENS,
        system=system,
        messages=messages,
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
    )
    text = "".join(block.text for block in resp.content if block.type == "text")
    return json.loads(text)


# Booking details from the user's latest text, plus the next SMS reply.
_PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "updates": {
            "type": "object",
            "additionalProperties": False,
            "description": (
                "Only fields the user stated or changed in their latest text. Omit the rest."
            ),
            "properties": {
                "restaurant_name": {"type": "string"},
                "restaurant_phone": {
                    "type": "string",
                    "description": "Phone number exactly as the user typed it.",
                },
                "party_size": {"type": "integer"},
                "date": {"type": "string", "description": "YYYY-MM-DD"},
                "time": {"type": "string", "description": "24h HH:MM"},
                "flexibility": {
                    "type": "string",
                    "description": (
                        "How far the time can move, e.g. '30 min either way', "
                        "'6-8pm', 'exact time only'."
                    ),
                },
                "reservation_name": {"type": "string"},
            },
        },
        "reply": {
            "type": "string",
            "description": (
                "One short SMS asking for the FIRST still-missing field only. "
                "Empty string if nothing is missing."
            ),
        },
    },
    "required": ["updates", "reply"],
}


def _planner_system(request: BookingRequest, missing_after: list[str]) -> str:
    now = datetime.now(DEMO_TIMEZONE)
    missing_text = ", ".join(_REQUIRED_FIELDS[name] for name in missing_after) or "nothing"
    return (
        "You are Avansa, an SMS assistant that books restaurant tables by phoning the "
        "restaurant for the user. Read the user's latest text and record any booking "
        "details in `updates`. Resolve relative dates ('Saturday', 'tonight') against "
        f"today: {now:%A %Y-%m-%d}, current time {now:%H:%M} America/Los_Angeles. "
        "'tonight' with no time means the user still owes a time.\n"
        f"Known so far: {json.dumps(request.__dict__)}\n"
        f"Still missing before this text: {missing_text}\n"
        "Then write `reply`: one short, friendly question for the first field that will "
        "STILL be missing after your updates (order: restaurant phone number, party size, "
        "date, time, time flexibility, name for the reservation). Ask one thing at a time. "
        "Plain text, no markdown. If nothing will be missing, reply with an empty string."
    )


async def plan_turn(conversation: Conversation, text: str) -> str:
    """Apply the user's text to the conversation and return the SMS reply.

    Claude extracts field updates and drafts the next question; the server, not
    the model, decides whether everything is collected. Returns "" when nothing
    is missing (the caller then starts the call).
    """
    request = conversation.request
    messages = [{"role": role, "content": msg} for role, msg in conversation.history]
    messages.append({"role": "user", "content": text})
    plan = await _structured(
        _planner_system(request, missing_fields(request)), messages, _PLAN_SCHEMA
    )
    apply_updates(request, plan.get("updates") or {})
    conversation.history.append(("user", text))

    if not missing_fields(request):
        return ""
    reply = (plan.get("reply") or "").strip()
    if not reply:
        # The model thought we were done, but the server disagrees. Ask plainly.
        reply = f"What's {_REQUIRED_FIELDS[missing_fields(request)[0]]}?"
    conversation.history.append(("assistant", reply))
    return reply


def apply_updates(request: BookingRequest, updates: dict[str, Any]) -> None:
    """Merge Claude's extracted fields into `request`, validating each one.

    Values that don't parse are dropped, so the planner simply asks again.
    """
    for key, value in updates.items():
        if value in (None, "") or not hasattr(request, key):
            continue
        if key == "restaurant_phone":
            value = normalize_e164(str(value))
        elif key == "party_size":
            value = _valid_or_none(value, int)
            value = value if value is not None and value >= 1 else None
        elif key == "date":
            value = _valid_or_none(value, lambda v: date.fromisoformat(v).isoformat())
        elif key == "time":
            value = _valid_or_none(value, lambda v: time.fromisoformat(v).strftime("%H:%M"))
        if value is not None:
            setattr(request, key, value)


def _valid_or_none(value: Any, parse: Any) -> Any:
    try:
        return parse(str(value))
    except ValueError:
        return None


# ── Outbound call ───────────────────────────────────────────────


@dataclass
class PlacedCall:
    """Result of starting an outbound demo call."""

    call_id: str  # Vapi call id
    dialed_number: str  # what we actually dialed (override, if set)
    real_number: str  # the restaurant's number


def display_time(request: BookingRequest) -> str:
    """Human-readable 'Saturday, Oct 4 at 7:00 PM' for the requested slot."""
    when = datetime.fromisoformat(f"{request.date}T{request.time}")
    return f"{when:%A, %b %-d at %-I:%M %p}"


def build_goal_prompt(request: BookingRequest) -> str:
    """System prompt for the outbound call: book this table, within these limits."""
    restaurant = request.restaurant_name or "the restaurant"
    return (
        f"You are an AI assistant phoning {restaurant} to book a table on behalf of "
        f"{request.reservation_name}. You are on a live phone call; keep every turn short "
        "and natural, and never use lists or markdown.\n\n"
        "Reservation request:\n"
        f"- Name: {request.reservation_name}\n"
        f"- Party size: {request.party_size}\n"
        f"- Date and time: {display_time(request)}\n"
        f"- Time flexibility: {request.flexibility}\n\n"
        "How to run the call:\n"
        "1. When they answer, say you're an AI assistant calling to book a table on behalf "
        f"of {request.reservation_name}, then make the request.\n"
        "2. If the requested time isn't available, negotiate only within the flexibility "
        "above. Never accept a time outside it, a different date, or a different party size.\n"
        "3. If they can book it, confirm the name, date, time, and party size back to them "
        "before hanging up.\n"
        "4. If nothing works within the flexibility, thank them and say you'll check back "
        "with your client.\n"
        "5. Never give out payment details or agree to deposits or fees; say your client "
        "will call back about those.\n"
        "6. If you reach voicemail or an automated menu you can't get past, hang up "
        "without leaving a message.\n"
        "7. When finished, thank them politely, say goodbye, and end the call with the "
        "endCall tool."
    )


async def place_call(to_number: str, goal_prompt: str, sender: str) -> PlacedCall:
    """Phone `to_number` from our Twilio number with the Vapi agent running `goal_prompt`.

    The Twilio number is passed to Vapi as a *transient* phone number (number +
    creds on this one request), so Twilio places the call from our existing
    number and Vapi runs the voice pipeline. The number's own inbound
    configuration is never modified. Vapi posts status and end-of-call events to
    PUBLIC_BASE_URL/demo/vapi/events.

    `DEMO_DIAL_OVERRIDE`, when set, replaces the number actually dialed; the real
    number is still logged and returned.

    Args:
        to_number: The restaurant's number, E.164.
        goal_prompt: System prompt for the call (replaces the receptionist prompt).
        sender: The user's E.164 number, recorded so the result can be texted back.

    Returns:
        The Vapi call id plus the dialed and real numbers.
    """
    missing = [
        name
        for name, value in {
            "VAPI_API_KEY": settings.vapi_api_key,
            "TWILIO_ACCOUNT_SID": settings.twilio_account_sid,
            "TWILIO_AUTH_TOKEN": settings.twilio_auth_token,
            "TWILIO_FROM_NUMBER": settings.twilio_from_number,
            "PUBLIC_BASE_URL": settings.public_base_url,
        }.items()
        if not value
    ]
    if missing:
        raise RuntimeError(f"Cannot place demo call; missing env: {', '.join(missing)}")

    dialed = normalize_e164(settings.demo_dial_override or "") or to_number
    log.info("demo.place_call", real_number=to_number, dialed_number=dialed, sender=sender)

    vapi_provider = "anthropic" if settings.llm_provider == "anthropic" else "openai"
    server: dict[str, Any] = {"url": f"{settings.public_base_url}/demo/vapi/events"}
    if settings.vapi_webhook_secret:
        server["secret"] = settings.vapi_webhook_secret
    payload = {
        "phoneNumber": {
            "twilioPhoneNumber": settings.twilio_from_number,
            "twilioAccountSid": settings.twilio_account_sid,
            "twilioAuthToken": settings.twilio_auth_token,
        },
        "customer": {"number": dialed},
        "assistant": {
            "name": "Avansa Restaurant Booking Demo",
            # The restaurant answers first ("Hi, Din Tai Fung"); the opener comes
            # from the goal prompt so it can respond to how they picked up.
            "firstMessageMode": "assistant-waits-for-user",
            "model": {
                "provider": vapi_provider,
                "model": settings.voice_model,
                "messages": [{"role": "system", "content": goal_prompt}],
                "tools": [{"type": "endCall"}],
            },
            "voice": dict(_VAPI_VOICE_DEFAULTS),
            "transcriber": {"provider": "deepgram", "model": "nova-3", "language": "en"},
            "maxDurationSeconds": _MAX_CALL_SECONDS,
            "serverMessages": ["end-of-call-report", "status-update"],
            "server": server,
            "metadata": {"demo": "restaurant_booking", "sender": sender},
        },
    }
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(
            _VAPI_CALL_URL,
            headers={"Authorization": f"Bearer {settings.vapi_api_key}"},
            json=payload,
        )
    if resp.status_code >= 400:
        raise RuntimeError(f"Vapi call create failed ({resp.status_code}): {resp.text[:300]}")
    call_id = resp.json()["id"]
    call_senders[call_id] = sender
    return PlacedCall(call_id=call_id, dialed_number=dialed, real_number=to_number)


async def start_booking_call(sender: str) -> None:
    """Place the call for `sender`'s completed request; text them if it fails.

    Runs as a background task after the "Calling ... now" reply goes out.
    """
    conversation = conversations[sender]
    request = conversation.request
    try:
        placed = await place_call(
            request.restaurant_phone or "", build_goal_prompt(request), sender
        )
    except Exception as exc:
        log.error("demo.place_call_failed", sender=sender, error=str(exc))
        conversation.active_call_id = None
        await text_user(sender, "Sorry, I couldn't place that call. Text again to retry.")
        return
    conversation.active_call_id = placed.call_id
    if placed.dialed_number != placed.real_number:
        await text_user(
            sender,
            f"(Demo: dialing {placed.dialed_number} in place of the restaurant's "
            f"real number {placed.real_number}.)",
        )


# ── After the call ──────────────────────────────────────────────


# What the restaurant phone call actually achieved.
_OUTCOME_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "booked": {"type": "boolean", "description": "True only if the restaurant confirmed."},
        "restaurant": {"type": "string"},
        "date": {"type": "string", "description": "Confirmed date, YYYY-MM-DD, or ''"},
        "time": {"type": "string", "description": "Confirmed time, 24h HH:MM, or ''"},
        "partySize": {"type": "integer"},
        "name": {"type": "string", "description": "Name the booking is under"},
        "notes": {
            "type": "string",
            "description": "One short sentence: what happened, alternatives offered, caveats.",
        },
    },
    "required": ["booked", "restaurant", "date", "time", "partySize", "name", "notes"],
}


async def extract_outcome(transcript: str, request: BookingRequest) -> dict[str, Any]:
    """Ask Claude for {booked, restaurant, date, time, partySize, name, notes} from a transcript."""
    system = (
        "You read transcripts of an AI assistant phoning a restaurant to book a table and "
        "report the outcome. Use the confirmed details from the call, not the original "
        "request, when they differ. `booked` is true only if the restaurant clearly "
        f"confirmed a reservation. Original request: {json.dumps(request.__dict__)}"
    )
    return await _structured(
        system,
        [{"role": "user", "content": f"Transcript:\n{transcript or '(empty)'}"}],
        _OUTCOME_SCHEMA,
    )


def google_calendar_link(title: str, day: str, start: str, location: str) -> str:
    """Google Calendar add-event URL for a reservation.

    Args:
        title: Event title.
        day: ISO date, YYYY-MM-DD.
        start: 24h HH:MM, America/Los_Angeles wall time.
        location: Free-text location (restaurant name/address).

    Returns:
        A calendar.google.com TEMPLATE link. Dates are local wall-clock times with
        an explicit `ctz`, so Google renders them in America/Los_Angeles.
    """
    begin = datetime.fromisoformat(f"{day}T{start}")
    end = begin + _RESERVATION_DURATION
    params = {
        "action": "TEMPLATE",
        "text": title,
        "dates": f"{begin:%Y%m%dT%H%M%S}/{end:%Y%m%dT%H%M%S}",
        "location": location,
        "ctz": "America/Los_Angeles",
    }
    return f"https://calendar.google.com/calendar/render?{urlencode(params)}"


def format_result_sms(outcome: dict[str, Any], request: BookingRequest) -> str:
    """The text the user receives after the call."""
    restaurant = outcome.get("restaurant") or request.restaurant_name or "the restaurant"
    notes = (outcome.get("notes") or "").strip()
    if not outcome.get("booked"):
        return f"Couldn't book {restaurant}. {notes}".strip()

    day = outcome.get("date") or request.date or ""
    start = outcome.get("time") or request.time or ""
    party = outcome.get("partySize") or request.party_size
    name = outcome.get("name") or request.reservation_name
    try:
        when = display_time(BookingRequest(date=day, time=start))
        link = google_calendar_link(f"Dinner at {restaurant}", day, start, restaurant)
    except ValueError:
        # Booked, but the call didn't yield a parseable date/time: still report it.
        return f"Booked at {restaurant} for {party}, under {name}. {notes}".strip()
    return (
        f"Booked! {restaurant}, {when}, party of {party}, under {name}. {notes}\n"
        f"Add to calendar: {link}"
    ).strip()


async def handle_call_ended(call_id: str, transcript: str) -> None:
    """Extract the call outcome, text it to the user, and clear their conversation."""
    sender = call_senders.pop(call_id, None)
    if sender is None:
        log.warning("demo.call_ended_unknown", call_id=call_id)
        return
    conversation = conversations.get(sender) or Conversation()
    try:
        outcome = await extract_outcome(transcript, conversation.request)
        message = format_result_sms(outcome, conversation.request)
        log.info("demo.call_outcome", call_id=call_id, sender=sender, outcome=outcome)
    except Exception as exc:
        log.error("demo.extract_failed", call_id=call_id, error=str(exc))
        message = (
            "The call finished, but I couldn't read the result. Please check with the restaurant."
        )
    await text_user(sender, message)
    conversations.pop(sender, None)


async def text_user(to: str, body: str) -> None:
    """Send an out-of-band SMS (anything not returned in the webhook's TwiML)."""
    async with AsyncSessionLocal() as db:
        result = await send_sms(db, to, body)
    if not result.ok:
        log.error("demo.sms_failed", to=to, status=result.status, error=result.error)


# ── Inbound SMS entry point ─────────────────────────────────────


async def handle_inbound_sms(sender: str, text: str) -> tuple[str, bool]:
    """Advance `sender`'s conversation with their new text.

    Returns:
        (reply text, whether the caller should now start the booking call).
    """
    text = text.strip()
    if text.lower() in _RESET_WORDS:
        conversations.pop(sender, None)
        return "OK, starting over. Which restaurant would you like me to book?", False

    conversation = conversations.setdefault(sender, Conversation())
    if conversation.active_call_id:
        name = conversation.request.restaurant_name or "the restaurant"
        return f"I'm on the phone with {name} now. I'll text you the result.", False

    reply = await plan_turn(conversation, text)
    if reply:
        return reply, False
    conversation.active_call_id = CALL_PENDING
    name = conversation.request.restaurant_name or conversation.request.restaurant_phone
    return f"Calling {name} now...", True
