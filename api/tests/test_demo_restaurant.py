"""Tests for the SMS restaurant booking demo (app/demo/). Claude, Vapi, and Twilio are mocked."""

from __future__ import annotations

import base64
import hmac
from hashlib import sha1
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx
from httpx import ASGITransport, AsyncClient

from app.core.config import settings
from app.demo import restaurant_booking as booking
from app.main import app

SENDER = "+14255550100"
PUBLIC = "https://demo.ngrok.test"
TOKEN = "test-twilio-token"


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch: pytest.MonkeyPatch) -> None:
    booking.conversations.clear()
    booking.call_senders.clear()
    monkeypatch.setattr(settings, "public_base_url", PUBLIC)
    monkeypatch.setattr(settings, "twilio_auth_token", TOKEN)
    monkeypatch.setattr(settings, "twilio_account_sid", "ACtest")
    monkeypatch.setattr(settings, "twilio_from_number", "+14255559999")
    monkeypatch.setattr(settings, "vapi_api_key", "vapi-test")
    monkeypatch.setattr(settings, "vapi_webhook_secret", None)
    monkeypatch.setattr(settings, "demo_dial_override", None)


def _complete_request() -> booking.BookingRequest:
    return booking.BookingRequest(
        restaurant_name="Din Tai Fung",
        restaurant_phone="+14255551234",
        party_size=4,
        date="2026-10-04",
        time="19:00",
        flexibility="30 min either way",
        reservation_name="David",
    )


# ── Pure helpers ───────────────────────────────────────────────


@pytest.mark.parametrize(
    ("day", "start", "expected_dates"),
    [
        ("2026-10-04", "19:00", "20261004T190000/20261004T203000"),
        # Late seating rolls the end time past midnight into the next day.
        ("2026-12-31", "23:30", "20261231T233000/20270101T010000"),
    ],
)
def test_google_calendar_link(day: str, start: str, expected_dates: str) -> None:
    link = booking.google_calendar_link("Dinner at DTF", day, start, "Din Tai Fung, Bellevue")
    query = parse_qs(urlparse(link).query)
    assert link.startswith("https://calendar.google.com/calendar/render?")
    assert query["action"] == ["TEMPLATE"]
    assert query["dates"] == [expected_dates]
    assert query["ctz"] == ["America/Los_Angeles"]
    assert query["text"] == ["Dinner at DTF"]
    assert query["location"] == ["Din Tai Fung, Bellevue"]


@pytest.mark.parametrize(
    ("updates", "field", "expected"),
    [
        ({"restaurant_phone": "425-555-1234"}, "restaurant_phone", "+14255551234"),
        ({"restaurant_phone": "12"}, "restaurant_phone", None),
        ({"party_size": 4}, "party_size", 4),
        ({"party_size": 0}, "party_size", None),
        ({"party_size": "lots"}, "party_size", None),
        ({"date": "2026-10-04"}, "date", "2026-10-04"),
        ({"date": "Saturday"}, "date", None),
        ({"time": "19:00"}, "time", "19:00"),
        ({"time": "7pm"}, "time", None),
        ({"flexibility": ""}, "flexibility", None),
        ({"not_a_field": "x"}, "reservation_name", None),
    ],
)
def test_apply_updates_validates(updates: dict[str, Any], field: str, expected: Any) -> None:
    request = booking.BookingRequest()
    booking.apply_updates(request, updates)
    assert getattr(request, field) == expected


def test_missing_fields_order_and_complete() -> None:
    assert booking.missing_fields(booking.BookingRequest())[0] == "restaurant_phone"
    assert booking.missing_fields(_complete_request()) == []


def test_format_result_booked_has_calendar_link() -> None:
    outcome = {
        "booked": True,
        "restaurant": "Din Tai Fung",
        "date": "2026-10-04",
        "time": "19:30",
        "partySize": 4,
        "name": "David",
        "notes": "Moved to 7:30.",
    }
    text = booking.format_result_sms(outcome, _complete_request())
    assert text.startswith("Booked! Din Tai Fung, Sunday, Oct 4 at 7:30 PM, party of 4")
    assert "calendar.google.com" in text


def test_format_result_not_booked_has_no_link() -> None:
    outcome = {"booked": False, "restaurant": "Din Tai Fung", "notes": "Fully booked."}
    text = booking.format_result_sms(outcome, _complete_request())
    assert text == "Couldn't book Din Tai Fung. Fully booked."


# ── Conversation flow ──────────────────────────────────────────


async def test_conversation_asks_until_complete_then_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Each fake Claude turn supplies one field; the server decides when it's done.
    turns = iter(
        [
            {"updates": {"restaurant_phone": "425-555-1234"}, "reply": "How many people?"},
            {"updates": {"party_size": 4}, "reply": "What day and time?"},
            {"updates": {"date": "2026-10-04", "time": "19:00"}, "reply": "How flexible?"},
            {"updates": {"flexibility": "30 min"}, "reply": "What name?"},
            {"updates": {"reservation_name": "David"}, "reply": ""},
        ]
    )

    async def fake_tool(*_args: Any) -> dict[str, Any]:
        return next(turns)

    monkeypatch.setattr(booking, "_structured", fake_tool)

    replies = [
        await booking.handle_inbound_sms(SENDER, text)
        for text in ["Book a table at 425-555-1234", "4", "Sat 7pm", "30 min", "David"]
    ]
    assert replies[:4] == [
        ("How many people?", False),
        ("What day and time?", False),
        ("How flexible?", False),
        ("What name?", False),
    ]
    assert replies[4] == ("Calling +14255551234 now...", True)

    # A text while the call is starting must not trigger a second call.
    reply, start = await booking.handle_inbound_sms(SENDER, "hello?")
    assert start is False
    assert "on the phone" in reply


async def test_model_claims_done_but_fields_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_tool(*_args: Any) -> dict[str, Any]:
        return {"updates": {"restaurant_phone": "4255551234"}, "reply": ""}

    monkeypatch.setattr(booking, "_structured", fake_tool)
    reply, start = await booking.handle_inbound_sms(SENDER, "call 4255551234")
    assert start is False
    assert reply == "What's party size?"


async def test_reset_clears_state() -> None:
    booking.conversations[SENDER] = booking.Conversation(request=_complete_request())
    reply, start = await booking.handle_inbound_sms(SENDER, "Reset")
    assert SENDER not in booking.conversations
    assert start is False
    assert "starting over" in reply


# ── Outbound call ──────────────────────────────────────────────


@pytest.mark.parametrize(
    ("override", "expected_dialed"),
    [(None, "+14255551234"), ("206-555-0000", "+12065550000")],
)
@respx.mock
async def test_place_call_payload(
    monkeypatch: pytest.MonkeyPatch, override: str | None, expected_dialed: str
) -> None:
    monkeypatch.setattr(settings, "demo_dial_override", override)
    route = respx.post("https://api.vapi.ai/call").mock(
        return_value=httpx.Response(201, json={"id": "call-1"})
    )
    placed = await booking.place_call("+14255551234", "GOAL PROMPT", SENDER)

    assert placed == booking.PlacedCall("call-1", expected_dialed, "+14255551234")
    assert booking.call_senders["call-1"] == SENDER
    sent = route.calls.last.request
    body = httpx.Response(200, content=sent.content).json()
    assert body["customer"] == {"number": expected_dialed}
    assert body["phoneNumber"]["twilioPhoneNumber"] == "+14255559999"
    assert body["assistant"]["model"]["messages"] == [{"role": "system", "content": "GOAL PROMPT"}]
    assert body["assistant"]["server"]["url"] == f"{PUBLIC}/demo/vapi/events"


async def test_place_call_requires_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "public_base_url", None)
    with pytest.raises(RuntimeError, match="PUBLIC_BASE_URL"):
        await booking.place_call("+14255551234", "x", SENDER)


def test_goal_prompt_carries_request() -> None:
    prompt = booking.build_goal_prompt(_complete_request())
    for expected in ["AI assistant", "Din Tai Fung", "David", "4", "7:00 PM", "30 min"]:
        assert expected in prompt


async def test_call_ended_texts_outcome(monkeypatch: pytest.MonkeyPatch) -> None:
    booking.conversations[SENDER] = booking.Conversation(request=_complete_request())
    booking.call_senders["call-1"] = SENDER
    sent: list[tuple[str, str]] = []

    async def fake_extract(_transcript: str, _request: Any) -> dict[str, Any]:
        return {"booked": False, "restaurant": "Din Tai Fung", "notes": "Closed."}

    async def fake_text(to: str, body: str) -> None:
        sent.append((to, body))

    monkeypatch.setattr(booking, "extract_outcome", fake_extract)
    monkeypatch.setattr(booking, "text_user", fake_text)
    await booking.handle_call_ended("call-1", "transcript")

    assert sent == [(SENDER, "Couldn't book Din Tai Fung. Closed.")]
    assert SENDER not in booking.conversations
    assert "call-1" not in booking.call_senders


# ── Webhooks ───────────────────────────────────────────────────


def _sign(url: str, params: dict[str, str]) -> str:
    data = url + "".join(f"{k}{params[k]}" for k in sorted(params))
    return base64.b64encode(hmac.new(TOKEN.encode(), data.encode(), sha1).digest()).decode()


@pytest.mark.parametrize("signature", [None, "bogus"])
async def test_sms_webhook_rejects_unsigned(signature: str | None) -> None:
    headers = {"X-Twilio-Signature": signature} if signature else {}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        resp = await client.post("/demo/sms", data={"From": SENDER, "Body": "hi"}, headers=headers)
    assert resp.status_code == 403


async def test_sms_webhook_replies_with_twiml(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_tool(*_args: Any) -> dict[str, Any]:
        return {"updates": {}, "reply": "What's the restaurant's number? <3 & thanks"}

    monkeypatch.setattr(booking, "_structured", fake_tool)
    params = {"From": SENDER, "Body": "book dinner"}
    headers = {"X-Twilio-Signature": _sign(f"{PUBLIC}/demo/sms", params)}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        resp = await client.post("/demo/sms", data=params, headers=headers)
    assert resp.status_code == 200
    assert resp.text == (
        "<Response><Message>What's the restaurant's number? &lt;3 &amp; thanks</Message></Response>"
    )


async def test_vapi_events_rejects_wrong_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "vapi_webhook_secret", "s3cret")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        resp = await client.post(
            "/demo/vapi/events", json={"message": {}}, headers={"X-Vapi-Secret": "nope"}
        )
    assert resp.status_code == 403
