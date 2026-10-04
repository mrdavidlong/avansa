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
    assert reply == "How many people?"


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
    for expected in ["Din Tai Fung", "David", "4", "7:00 PM", "30 min"]:
        assert expected in prompt


def test_goal_prompt_opens_with_request_and_discloses_when_asked() -> None:
    request = _complete_request()
    prompt = booking.build_goal_prompt(request)
    opening = (
        f"Hi! I'd like to book a table for 4 on {booking.display_time(request)}, "
        "under the name David."
    )
    assert opening in prompt
    assert "don't open by saying you're an AI" in prompt
    assert "say truthfully that you're an automated assistant booking for David" in prompt
    assert "Never claim to be human" in prompt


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


# ── Places lookup (Milestone 2) ────────────────────────────────


def _place(name: str, address: str, phone: str | None, rating: float = 4.5) -> dict[str, Any]:
    place: dict[str, Any] = {
        "displayName": {"text": name},
        "formattedAddress": address,
        "rating": rating,
        "userRatingCount": 100,
    }
    if phone:
        place["internationalPhoneNumber"] = phone
    return place


DTF_PLACES = [
    _place("Din Tai Fung", "700 Bellevue Way NE, Bellevue, WA", "+1 425-698-1095"),
    _place("Din Tai Fung", "2621 NE 46th St, Seattle, WA", "+1 206-525-0958"),
    _place("Din Tai Fung Kiosk", "No phone, WA", None),
]


def _mock_places(places: list[dict[str, Any]]) -> respx.Route:
    return respx.post("https://places.googleapis.com/v1/places:searchText").mock(
        return_value=httpx.Response(200, json={"places": places})
    )


@respx.mock
async def test_search_places_parses_and_biases(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "google_places_api_key", "places-key")
    route = _mock_places(DTF_PLACES)
    results = await booking.search_places("Din Tai Fung")

    # The phoneless result is dropped: we can't call it.
    assert [r.phone for r in results] == ["+14256981095", "+12065250958"]
    assert results[0] == booking.PlaceCandidate(
        "Din Tai Fung", "700 Bellevue Way NE, Bellevue, WA", "+14256981095", 4.5, 100
    )
    sent = route.calls.last.request
    assert sent.headers["X-Goog-Api-Key"] == "places-key"
    body = httpx.Response(200, content=sent.content).json()
    assert body["textQuery"] == "Din Tai Fung"
    assert body["locationBias"]["circle"]["center"] == {"latitude": 47.6101, "longitude": -122.2015}


async def test_search_places_requires_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "google_places_api_key", None)
    with pytest.raises(RuntimeError, match="GOOGLE_PLACES_API_KEY"):
        await booking.search_places("anything")


def _scripted_planner(monkeypatch: pytest.MonkeyPatch, turns: list[dict[str, Any]]) -> None:
    script = iter(turns)

    async def fake(*_args: Any) -> dict[str, Any]:
        return next(script)

    monkeypatch.setattr(booking, "_structured", fake)


@respx.mock
async def test_multiple_locations_listed_then_picked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "google_places_api_key", "k")
    _mock_places(DTF_PLACES)
    _scripted_planner(
        monkeypatch,
        [
            {
                "updates": {"party_size": 4, "date": "2026-10-10", "time": "19:00"},
                "restaurant_search": "Din Tai Fung",
                "pick": 0,
                "reply": "Which restaurant?",
            },
            {"updates": {}, "restaurant_search": "", "pick": 2, "reply": "anything"},
        ],
    )
    reply, _ = await booking.handle_inbound_sms(SENDER, "Book Din Tai Fung for 4 Saturday 7pm")
    assert reply == (
        "Which location?\n"
        "1. Din Tai Fung, 700 Bellevue Way NE, Bellevue, WA\n"
        "2. Din Tai Fung, 2621 NE 46th St, Seattle, WA\n"
        "Reply with a number."
    )

    reply, _ = await booking.handle_inbound_sms(SENDER, "2")
    assert reply == (
        "Got it: Din Tai Fung, 2621 NE 46th St, Seattle, WA. "
        "How flexible is the time? (e.g. 30 min either way, or exact time only)"
    )
    request = booking.conversations[SENDER].request
    assert request.restaurant_phone == "+12065250958"
    assert booking.conversations[SENDER].candidates == []


@pytest.mark.parametrize(
    ("places", "expected_reply", "expected_phone"),
    [
        (
            DTF_PLACES[:1],
            "Found Din Tai Fung, 700 Bellevue Way NE, Bellevue, WA. How many people?",
            "+14256981095",
        ),
        ([], "I couldn't find Nowhere Cafe near Bellevue. Can you send its phone number?", None),
    ],
)
@respx.mock
async def test_single_or_no_match(
    monkeypatch: pytest.MonkeyPatch,
    places: list[dict[str, Any]],
    expected_reply: str,
    expected_phone: str | None,
) -> None:
    monkeypatch.setattr(settings, "google_places_api_key", "k")
    _mock_places(places)
    _scripted_planner(
        monkeypatch,
        [
            {
                "updates": {},
                "restaurant_search": "Nowhere Cafe" if not places else "Din Tai Fung",
                "pick": 0,
                "reply": "?",
            }
        ],
    )
    reply, start = await booking.handle_inbound_sms(SENDER, "book it")
    assert reply == expected_reply
    assert start is False
    assert booking.conversations[SENDER].request.restaurant_phone == expected_phone


async def test_pending_list_reshown_when_model_has_no_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation = booking.Conversation(
        candidates=[booking.PlaceCandidate("A", "1 Main St", "+14255550001")]
    )
    booking.conversations[SENDER] = conversation
    _scripted_planner(
        monkeypatch,
        [{"updates": {"party_size": 2}, "restaurant_search": "", "pick": 0, "reply": ""}],
    )
    reply, _ = await booking.handle_inbound_sms(SENDER, "2 people")
    assert reply == "Which location?\n1. A, 1 Main St\nReply with a number."
    assert conversation.request.party_size == 2


# ── Search by type (Milestone 3) ───────────────────────────────


def _cand(name: str, rating: float | None, count: int | None) -> booking.PlaceCandidate:
    return booking.PlaceCandidate(name, f"{name} St", "+14255550001", rating, count)


@pytest.mark.parametrize(
    ("places", "expected_order"),
    [
        # Thinly reviewed 5.0 is skipped when 3+ well-reviewed places exist.
        (
            [_cand("A", 4.2, 500), _cand("B", 5.0, 3), _cand("C", 4.6, 900), _cand("D", 4.4, 60)],
            ["C", "D", "A"],
        ),
        # Too few well-reviewed places: rank everything; ties break on review count.
        ([_cand("A", 4.5, 10), _cand("B", 4.5, 40), _cand("C", None, None)], ["B", "A", "C"]),
        ([], []),
    ],
)
def test_rank_by_rating(places: list[booking.PlaceCandidate], expected_order: list[str]) -> None:
    assert [p.name for p in booking.rank_by_rating(places)] == expected_order


RAMEN_PLACES = [
    _place("Kizuki Ramen", "3 Pike St, Seattle", "+1 425-555-0003", rating=4.3),
    _place("Ramen Danbo", "1222 Bellevue Way NE, Bellevue", "+1 425-555-0001", rating=4.6),
    _place("Ooink", "100 Main St, Bellevue", "+1 425-555-0002", rating=4.4),
    _place("Santouka", "4 Pike St, Seattle", "+1 425-555-0004", rating=4.2),
]


@respx.mock
async def test_type_search_lists_top_three_then_narrows_and_picks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "google_places_api_key", "k")
    route = respx.post("https://places.googleapis.com/v1/places:searchText")
    route.side_effect = [
        httpx.Response(200, json={"places": RAMEN_PLACES}),
        httpx.Response(200, json={"places": RAMEN_PLACES[1:3]}),
    ]
    _scripted_planner(
        monkeypatch,
        [
            {
                "updates": {"party_size": 2, "date": "2026-10-03"},
                "restaurant_search": "ramen restaurant Bellevue WA",
                "search_kind": "type",
                "pick": 0,
                "reply": "",
            },
            {
                "updates": {},
                "restaurant_search": "ramen restaurant downtown Bellevue WA",
                "search_kind": "type",
                "pick": 0,
                "reply": "",
            },
            {"updates": {}, "restaurant_search": "", "search_kind": "name", "pick": 2, "reply": ""},
        ],
    )
    reply, _ = await booking.handle_inbound_sms(SENDER, "find a good ramen place for 2 tonight")
    assert reply == (
        "Top picks:\n"
        "1. Ramen Danbo (4.6★, 100 reviews), 1222 Bellevue Way NE, Bellevue\n"
        "2. Ooink (4.4★, 100 reviews), 100 Main St, Bellevue\n"
        "3. Kizuki Ramen (4.3★, 100 reviews), 3 Pike St, Seattle\n"
        "Reply with a number, or tell me what to change."
    )

    reply, _ = await booking.handle_inbound_sms(SENDER, "only in Bellevue")
    assert reply.startswith("Top picks:\n1. Ramen Danbo")
    assert "Kizuki" not in reply

    reply, _ = await booking.handle_inbound_sms(SENDER, "2")
    assert reply == "Got it: Ooink, 100 Main St, Bellevue. What time?"
    assert booking.conversations[SENDER].request.restaurant_phone == "+14255550002"


@pytest.mark.parametrize(
    ("excluded", "expected_names"),
    [
        (None, ["Ramen Danbo", "Ooink", "Kizuki Ramen"]),
        (["kizuki"], ["Ramen Danbo", "Ooink", "Santouka"]),
        (["Kizuki", "OOINK", ""], ["Ramen Danbo", "Santouka"]),
    ],
)
@respx.mock
async def test_type_search_drops_excluded(
    monkeypatch: pytest.MonkeyPatch, excluded: list[str] | None, expected_names: list[str]
) -> None:
    monkeypatch.setattr(settings, "google_places_api_key", "k")
    _mock_places(RAMEN_PLACES)
    conversation = booking.Conversation()
    await booking.resolve_restaurant(conversation, "ramen", by_type=True, excluded=excluded)
    assert [c.name for c in conversation.candidates] == expected_names
