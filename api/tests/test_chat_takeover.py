"""Tests for web chat takeover (docs/plans/escalation.md, Phase 2b).

A person joins a customer's web chat (from their claim link or the Inbox),
the AI stays silent, their replies reach the widget through polling, and
they hand back. Also: the "nobody could join" message, and how team
replies appear in the AI's history. Sends and the agent are stubbed.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.context import (
    current_business_id,
    current_conversation_id,
    current_source,
    db_session,
)
from app.agents.graph import _db_messages_to_langchain
from app.agents.tools.messaging import handoff_to_human
from app.core.database import get_db
from app.main import app
from app.models import AlertRecipient, Business, Conversation, Customer, Message
from app.services import takeover
from app.services.claims import create_claim_link
from app.services.sms import SmsResult

pytestmark = pytest.mark.asyncio

# The dev-auth fallback signs in as the owner of this business (app/core/auth.py).
BIZ_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")


@pytest.fixture(autouse=True)
def _no_real_sends(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every text is recorded as sent, never really sent."""

    async def _sms(db, to: str, body: str, media_url: str | None = None, *, customer_of=None) -> SmsResult:  # noqa: ANN001
        return SmsResult(ok=True, status="sent", sid=f"SM_{uuid.uuid4().hex[:8]}")

    monkeypatch.setattr("app.services.owner_notifications.send_sms", _sms)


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


async def _chat(db: AsyncSession, channel: str = "chat", **fields) -> tuple[Business, Conversation]:
    """BIZ_ID with Tom and Sara on the alert list, and Jane's open escalated conversation on `channel`."""
    business = Business(
        id=BIZ_ID,
        name="Mike's HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
        settings_json={},
    )
    jane = Customer(business_id=BIZ_ID, name="Jane Doe", phone="+12065550100")
    db.add_all([business, jane])
    await db.flush()
    values = {
        "escalation_status": "needs_review",
        "escalation_trigger": "customer_requested",
        "escalation_reason": "wants a person",
        "escalated_at": datetime.now(UTC),
        **fields,
    }
    conv = Conversation(
        business_id=BIZ_ID, channel=channel, status="open", customer_id=jane.id, **values
    )
    db.add_all(
        [
            conv,
            AlertRecipient(
                business_id=BIZ_ID,
                position=0,
                name="Tom",
                phone="+12065550002",
                email="tom@mikes.test",
                sms_consent="granted",
            ),
            AlertRecipient(
                business_id=BIZ_ID,
                position=1,
                name="Sara",
                phone="+12065550003",
                sms_consent="granted",
            ),
        ]
    )
    await db.commit()
    return business, conv


async def _links(db: AsyncSession, conv: Conversation) -> dict[str, str]:
    """A claim token for Tom and for Sara on this conversation."""
    people = {p.name: p for p in (await db.scalars(select(AlertRecipient))).all()}
    tokens = {}
    for name in ("Tom", "Sara"):
        url = await create_claim_link(db, conv, people[name])
        tokens[name] = url.rsplit("/c/", 1)[1]
    await db.commit()
    return tokens


# ── The handoff's chat wording ───────────────────────────────────


async def _handoff(db: AsyncSession, conv: Conversation, trigger: str, phone: str = "") -> str:
    tokens = [
        db_session.set(db),
        current_business_id.set(str(conv.business_id)),
        current_conversation_id.set(str(conv.id)),
        current_source.set("web_chat"),
    ]
    try:
        return await handoff_to_human.ainvoke(
            {"reason": "wants a person", "trigger": trigger, "customer_phone": phone}
        )
    finally:
        for var, token in zip(
            [db_session, current_business_id, current_conversation_id, current_source],
            tokens,
            strict=True,
        ):
            var.reset(token)


@pytest.mark.parametrize(
    ("trigger", "expected_start"),
    [
        pytest.param(
            "customer_requested", "'I've asked a team member to join this chat.", id="normal"
        ),
        pytest.param(
            "emergency",
            "'I've flagged this as urgent and asked a team member to join this chat.",
            id="emergency",
        ),
    ],
)
async def test_chat_handoff_offers_to_bring_a_person_into_the_chat(
    db: AsyncSession, trigger: str, expected_start: str
) -> None:
    """In web chat with a callback number, the AI says someone is being asked to join, and the wait is flagged."""
    business = Business(
        id=BIZ_ID,
        name="Mike's HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
        settings_json={},
    )
    conv = Conversation(business_id=BIZ_ID, channel="chat", status="open")
    db.add_all([business, conv])
    await db.flush()

    result = await _handoff(db, conv, trigger, phone="2065550100")

    assert expected_start in result
    assert "they'll call you back as soon as they can" in result
    assert conv.state_json[takeover.AWAITING_KEY] is True


async def test_chat_handoff_without_a_number_asks_for_one_first(db: AsyncSession) -> None:
    """No number yet: the AI asks for one (nobody could call back) and no wait is flagged."""
    business = Business(
        id=BIZ_ID,
        name="Mike's HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
        settings_json={},
    )
    conv = Conversation(business_id=BIZ_ID, channel="chat", status="open")
    db.add_all([business, conv])
    await db.flush()

    result = await _handoff(db, conv, "customer_requested")

    assert "no callback number on file" in result
    assert takeover.AWAITING_KEY not in (conv.state_json or {})


# ── The chat endpoint and the widget's polling ───────────────────


async def test_a_normal_chat_turn_returns_the_saved_message_ids(
    db: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With nobody in the chat, the AI answers; the customer's and the reply's ids come back so polling won't repeat them."""

    async def _agent(**_kwargs) -> str:
        return "Happy to help!"

    monkeypatch.setattr("app.api.v1.chat.run_chat_turn", _agent)
    _, conv = await _chat(db)

    body = (
        await client.post(
            "/api/v1/chat/message",
            json={"business_id": str(BIZ_ID), "conversation_id": str(conv.id), "message": "hi"},
        )
    ).json()

    assert (body["reply"], body["human"]) == ("Happy to help!", None)
    saved = [await db.get(Message, uuid.UUID(i)) for i in body["message_ids"]]
    assert [(m.sender_type, m.body) for m in saved] == [
        ("customer", "hi"),
        ("ai", "Happy to help!"),
    ]


async def test_a_first_turn_also_reports_the_greetings_id(
    db: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new chat saves the greeting too; its id is returned so polling won't show the greeting twice."""

    async def _agent(**_kwargs) -> str:
        return "Hello!"

    monkeypatch.setattr("app.api.v1.chat.run_chat_turn", _agent)
    await _chat(db)

    body = (
        await client.post(
            "/api/v1/chat/message", json={"business_id": str(BIZ_ID), "message": "hi"}
        )
    ).json()

    saved = [await db.get(Message, uuid.UUID(i)) for i in body["message_ids"]]
    assert [m.sender_type for m in saved] == ["ai", "customer", "ai"]


async def test_while_a_person_is_in_the_chat_the_ai_stays_silent(
    db: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tom has taken over: the customer's message is saved, the AI isn't called, the reply is empty and names Tom."""

    async def _agent(**_kwargs) -> str:
        raise AssertionError("the AI must not answer during a takeover")

    monkeypatch.setattr("app.api.v1.chat.run_chat_turn", _agent)
    _, conv = await _chat(db, taken_over_by="Tom")

    body = (
        await client.post(
            "/api/v1/chat/message",
            json={
                "business_id": str(BIZ_ID),
                "conversation_id": str(conv.id),
                "message": "are you there?",
            },
        )
    ).json()

    assert (body["reply"], body["human"]) == (None, "Tom")
    saved = (await db.scalars(select(Message).where(Message.conversation_id == conv.id))).all()
    assert [(m.sender_type, m.body) for m in saved] == [("customer", "are you there?")]


async def test_polling_returns_new_ai_and_team_messages_and_who_is_in_the_chat(
    db: AsyncSession, client: AsyncClient
) -> None:
    """The widget gets the AI's and Tom's messages since its cursor (not the customer's own), Tom's name, and a visit is recorded."""
    _, conv = await _chat(db, taken_over_by="Tom")
    old, new = datetime(2026, 11, 8, 9, 0, tzinfo=UTC), datetime(2026, 11, 8, 10, 0, tzinfo=UTC)
    db.add_all(
        [
            Message(
                conversation_id=conv.id,
                direction="out",
                sender_type="ai",
                body="old",
                created_at=old,
            ),
            Message(
                conversation_id=conv.id,
                direction="in",
                sender_type="customer",
                body="hello?",
                created_at=new,
            ),
            Message(
                conversation_id=conv.id,
                direction="out",
                sender_type="owner",
                sender_name="Tom",
                body="Hi Jane, Tom here.",
                created_at=new,
            ),
        ]
    )
    await db.commit()
    before = datetime.now(UTC)

    response = await client.get(
        "/api/v1/chat/messages",
        params={
            "business_id": str(BIZ_ID),
            "conversation_id": str(conv.id),
            "after": "2026-11-08T09:30:00Z",
        },
    )

    body = response.json()
    assert [(m["sender_type"], m["sender_name"], m["body"]) for m in body["messages"]] == [
        ("owner", "Tom", "Hi Jane, Tom here.")
    ]
    assert body["human"] == "Tom"
    assert datetime.fromisoformat(
        body["server_time"]
    ) <= before - takeover.POLL_OVERLAP + timedelta(seconds=1)
    await db.refresh(conv)
    assert conv.visitor_seen_at is not None


async def test_resuming_a_chat_returns_every_message_including_the_customers(
    db: AsyncSession, client: AsyncClient
) -> None:
    """The widget reopened on another page of the site asks for the whole chat
    (include_customer=true, no cursor): it gets the greeting, the customer's
    message and the AI's reply, oldest first, so the visitor sees the same
    conversation they left."""
    _, conv = await _chat(db)
    times = [datetime(2026, 11, 15, 9, 0, second, tzinfo=UTC) for second in range(3)]
    db.add_all(
        [
            Message(
                conversation_id=conv.id,
                direction="out",
                sender_type="ai",
                body="Hi! How can I help?",
                created_at=times[0],
            ),
            Message(
                conversation_id=conv.id,
                direction="in",
                sender_type="customer",
                body="My AC is out",
                created_at=times[1],
            ),
            Message(
                conversation_id=conv.id,
                direction="out",
                sender_type="ai",
                body="Sorry to hear that. What's your name?",
                created_at=times[2],
            ),
        ]
    )
    await db.commit()

    response = await client.get(
        "/api/v1/chat/messages",
        params={
            "business_id": str(BIZ_ID),
            "conversation_id": str(conv.id),
            "include_customer": "true",
        },
    )

    assert response.status_code == 200
    assert [(m["sender_type"], m["body"]) for m in response.json()["messages"]][-3:] == [
        ("ai", "Hi! How can I help?"),
        ("customer", "My AC is out"),
        ("ai", "Sorry to hear that. What's your name?"),
    ]


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        pytest.param({"business_id": str(uuid.uuid4())}, 404, id="another-business"),
        pytest.param({"conversation_id": "not-a-uuid"}, 422, id="bad-id"),
    ],
)
async def test_polling_someone_elses_or_a_bad_conversation_fails(
    db: AsyncSession, client: AsyncClient, params: dict, expected: int
) -> None:
    """The conversation id only works with its own business id; malformed ids are a 422."""
    _, conv = await _chat(db)
    query = {"business_id": str(BIZ_ID), "conversation_id": str(conv.id), **params}

    assert (await client.get("/api/v1/chat/messages", params=query)).status_code == expected


async def test_polling_a_phone_conversation_is_404(db: AsyncSession, client: AsyncClient) -> None:
    """Only web chats can be polled."""
    _, conv = await _chat(db, channel="phone")
    response = await client.get(
        "/api/v1/chat/messages",
        params={"business_id": str(BIZ_ID), "conversation_id": str(conv.id)},
    )
    assert response.status_code == 404


# ── "Nobody could join" ──────────────────────────────────────────


async def _poll(client: AsyncClient, conv: Conversation) -> list[str]:
    body = (
        await client.get(
            "/api/v1/chat/messages",
            params={"business_id": str(BIZ_ID), "conversation_id": str(conv.id)},
        )
    ).json()
    return [m["body"] for m in body["messages"]]


async def test_when_nobody_joins_the_customer_is_told_once_who_will_call(
    db: AsyncSession, client: AsyncClient
) -> None:
    """Promised a person 4 minutes ago and nobody came: one AI message with Jane's number, never repeated."""
    _, conv = await _chat(
        db,
        escalated_at=datetime.now(UTC) - timedelta(minutes=4),
        state_json={takeover.AWAITING_KEY: True},
    )

    first, second = await _poll(client, conv), await _poll(client, conv)

    expected = "Sorry, nobody on the team could join the chat just now. Someone will call you at (206) 555-0100 as soon as they can."
    assert first == [expected]
    assert second.count(expected) == 1


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({"escalation_claimed_by": "Tom"}, id="someone-claimed-it"),
        pytest.param({"taken_over_by": "Tom"}, id="someone-is-in-the-chat"),
        pytest.param({"escalated_at": "recent"}, id="under-three-minutes"),
        pytest.param({"state_json": {}}, id="never-promised-a-person"),
        pytest.param({"escalation_status": "handled"}, id="already-handled"),
    ],
)
async def test_no_nobody_joined_message_when_it_does_not_apply(
    db: AsyncSession, client: AsyncClient, fields: dict
) -> None:
    """Claimed, joined, too soon, never promised, or handled: no "nobody could join" message."""
    base = {
        "escalated_at": datetime.now(UTC) - timedelta(minutes=4),
        "state_json": {takeover.AWAITING_KEY: True},
    }
    base.update(fields)
    if base["escalated_at"] == "recent":
        base["escalated_at"] = datetime.now(UTC) - timedelta(minutes=1)
    status = base.pop("escalation_status", None)
    _, conv = await _chat(db, **base)
    if status:
        conv.escalation_status = status
        await db.commit()

    assert await _poll(client, conv) == []


# ── Joining from the claim link ──────────────────────────────────


async def test_the_claimer_joins_replies_and_hands_back(
    db: AsyncSession, client: AsyncClient
) -> None:
    """Tom joins (which also claims it), replies under his name, and hands back to the AI."""
    _, conv = await _chat(db)
    tokens = await _links(db, conv)

    joined = (await client.post(f"/api/v1/claims/{tokens['Tom']}/join")).json()
    reply = await client.post(
        f"/api/v1/claims/{tokens['Tom']}/messages", json={"body": "Hi Jane, Tom here."}
    )
    back = (await client.post(f"/api/v1/claims/{tokens['Tom']}/hand-back")).json()

    assert (joined["claimed_by"], joined["taken_over_by"], joined["in_chat_you"]) == (
        "Tom",
        "Tom",
        True,
    )
    assert reply.status_code == 201
    assert (reply.json()["sender_type"], reply.json()["sender_name"]) == ("owner", "Tom")
    assert (back["taken_over_by"], back["in_chat_you"]) == (None, False)
    await db.refresh(conv)
    assert conv.taken_over_by is None and conv.escalation_claimed_by == "Tom"


@pytest.mark.parametrize("action", ["join", "reply", "hand-back", "messages"])
async def test_someone_who_did_not_claim_it_cannot_take_part(
    db: AsyncSession, client: AsyncClient, action: str
) -> None:
    """Tom is in the chat; Sara's link gets a 409 for joining, replying, handing back or reading the chat."""
    _, conv = await _chat(db)
    tokens = await _links(db, conv)
    await client.post(f"/api/v1/claims/{tokens['Tom']}/join")
    url = f"/api/v1/claims/{tokens['Sara']}"

    if action == "join":
        response = await client.post(f"{url}/join")
    elif action == "reply":
        response = await client.post(f"{url}/messages", json={"body": "me too"})
    elif action == "hand-back":
        response = await client.post(f"{url}/hand-back")
    else:
        response = await client.get(f"{url}/messages")

    assert response.status_code == 409


async def test_replying_before_joining_is_refused(db: AsyncSession, client: AsyncClient) -> None:
    """Tom claimed it but never joined: his reply is a 409 "Join the chat first"."""
    _, conv = await _chat(db)
    tokens = await _links(db, conv)
    await client.post(f"/api/v1/claims/{tokens['Tom']}/claim")

    response = await client.post(f"/api/v1/claims/{tokens['Tom']}/messages", json={"body": "hello"})

    assert response.status_code == 409
    assert response.json()["detail"] == "Join the chat first."


async def test_an_empty_reply_is_rejected(db: AsyncSession, client: AsyncClient) -> None:
    _, conv = await _chat(db)
    tokens = await _links(db, conv)
    await client.post(f"/api/v1/claims/{tokens['Tom']}/join")

    assert (
        await client.post(f"/api/v1/claims/{tokens['Tom']}/messages", json={"body": ""})
    ).status_code == 422


async def test_a_phone_escalation_cannot_be_joined(db: AsyncSession, client: AsyncClient) -> None:
    """There's no chat to join on a phone escalation: 409."""
    _, conv = await _chat(db, channel="phone")
    tokens = await _links(db, conv)

    response = await client.post(f"/api/v1/claims/{tokens['Tom']}/join")

    assert response.status_code == 409


@pytest.mark.parametrize(("seconds_ago", "expected"), [(5, True), (120, False)])
async def test_claim_page_says_whether_the_customer_is_still_in_the_chat(
    db: AsyncSession, client: AsyncClient, seconds_ago: int, expected: bool
) -> None:
    """The widget checked in 5s ago: still there. Two minutes ago: gone."""
    _, conv = await _chat(db, visitor_seen_at=datetime.now(UTC) - timedelta(seconds=seconds_ago))
    tokens = await _links(db, conv)

    assert (await client.get(f"/api/v1/claims/{tokens['Tom']}")).json()[
        "customer_in_chat"
    ] is expected


async def test_the_person_in_the_chat_sees_the_customers_messages_too(
    db: AsyncSession, client: AsyncClient
) -> None:
    """Unlike the widget, the claim page's chat includes what the customer wrote."""
    _, conv = await _chat(db)
    tokens = await _links(db, conv)
    await client.post(f"/api/v1/claims/{tokens['Tom']}/join")
    db.add(
        Message(conversation_id=conv.id, direction="in", sender_type="customer", body="still here")
    )
    await db.commit()

    body = (await client.get(f"/api/v1/claims/{tokens['Tom']}/messages")).json()

    assert "still here" in [m["body"] for m in body["messages"]]


# ── Taking over from the Inbox ───────────────────────────────────


async def test_inbox_takeover_hand_back_and_reply(db: AsyncSession, client: AsyncClient) -> None:
    """Signed in (not on the alert list): take over as "A team member", hand back, then a reply takes over again."""
    _, conv = await _chat(db)

    taken = (await client.post(f"/api/v1/conversations/{conv.id}/takeover")).json()
    back = (await client.post(f"/api/v1/conversations/{conv.id}/handback")).json()
    reply = await client.post(
        f"/api/v1/conversations/{conv.id}/reply", json={"body": "Hi, it's the team."}
    )

    assert taken["taken_over_by"] == "A team member"
    assert back["taken_over_by"] is None
    assert reply.status_code == 201
    assert reply.json()["sender_name"] == "A team member"
    await db.refresh(conv)
    assert conv.taken_over_by == "A team member"


async def test_inbox_user_on_the_alert_list_shows_by_name(
    db: AsyncSession, client: AsyncClient
) -> None:
    """A signed-in user whose email is on the alert list (Tom) takes over as "Tom"."""
    _, conv = await _chat(db)
    tom = (await db.scalars(select(AlertRecipient).where(AlertRecipient.name == "Tom"))).one()
    tom.email = "avansa.biz1@gmail.com"  # the dev-auth fallback user's email
    await db.commit()

    taken = (await client.post(f"/api/v1/conversations/{conv.id}/takeover")).json()

    assert taken["taken_over_by"] == "Tom"


@pytest.mark.parametrize("action", ["takeover", "reply"])
async def test_inbox_does_not_talk_over_someone_in_the_chat(
    db: AsyncSession, client: AsyncClient, action: str
) -> None:
    """Sara joined through her claim link: the Inbox's take over and reply are 409s."""
    _, conv = await _chat(db)
    tokens = await _links(db, conv)
    await client.post(f"/api/v1/claims/{tokens['Sara']}/join")

    if action == "takeover":
        response = await client.post(f"/api/v1/conversations/{conv.id}/takeover")
    else:
        response = await client.post(f"/api/v1/conversations/{conv.id}/reply", json={"body": "hi"})

    assert response.status_code == 409


async def test_inbox_takeover_of_another_business_or_a_phone_call_fails(
    db: AsyncSession, client: AsyncClient
) -> None:
    """Another business's chat is a 404; a phone conversation is a 409."""
    _, phone_conv = await _chat(db, channel="phone")
    other = Business(
        id=uuid.uuid4(),
        name="Other",
        timezone="UTC",
        vertical="hvac",
        plan="standard",
        settings_json={},
    )
    theirs = Conversation(business_id=other.id, channel="chat", status="open")
    db.add_all([other, theirs])
    await db.commit()

    assert (await client.post(f"/api/v1/conversations/{theirs.id}/takeover")).status_code == 404
    assert (await client.post(f"/api/v1/conversations/{phone_conv.id}/takeover")).status_code == 409


# ── The AI's view after hand-back ────────────────────────────────


async def test_team_replies_are_labeled_in_the_ais_history() -> None:
    """After hand-back the AI sees Tom's reply as said by Tom, so it won't contradict him."""
    conv_id = uuid.uuid4()
    history = _db_messages_to_langchain(
        [
            Message(conversation_id=conv_id, direction="in", sender_type="customer", body="When?"),
            Message(
                conversation_id=conv_id,
                direction="out",
                sender_type="owner",
                sender_name="Tom",
                body="I'll come by at 3.",
            ),
            Message(
                conversation_id=conv_id, direction="out", sender_type="owner", body="Anything else?"
            ),
        ]
    )

    assert [m.content for m in history] == [
        "When?",
        "[Tom from the team wrote:] I'll come by at 3.",
        "[A team member wrote:] Anything else?",
    ]
