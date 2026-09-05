"""Endpoint tests for the inbound SMS webhook (POST /api/v1/sms/inbound).

Covers STOP/START/HELP handling, the TwiML reply shape, and the fact that
opt-outs are recorded against the (customer number, Avansa number) pair rather
than on a Customer row. Ledger semantics themselves live in test_sms_opt_out.py.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.main import app
from app.models import ALL_SENDING_NUMBERS, SmsOptOut

# The Avansa number the customer texted — Twilio's `To` on an inbound message.
AVANSA_NUMBER = "+14255559999"
CUSTOMER_NUMBER = "+14255550100"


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


async def _opt_outs(db: AsyncSession) -> list[tuple[str, str]]:
    """Every opt-out row as (phone, from_number), for assertions."""
    rows = (await db.execute(select(SmsOptOut.phone, SmsOptOut.from_number))).all()
    return [(phone, from_number) for phone, from_number in rows]


@pytest.mark.asyncio
@pytest.mark.parametrize("keyword", ["STOP", "stop", "Unsubscribe", "CANCEL", "quit", "stopall"])
async def test_stop_keywords_record_opt_out(
    client: AsyncClient, db: AsyncSession, keyword: str
) -> None:
    resp = await client.post(
        "/api/v1/sms/inbound",
        data={"From": CUSTOMER_NUMBER, "To": AVANSA_NUMBER, "Body": keyword},
    )
    assert resp.status_code == 200
    assert "unsubscribed" in resp.text.lower()
    assert resp.headers["content-type"].startswith("application/xml")

    assert await _opt_outs(db) == [(CUSTOMER_NUMBER, AVANSA_NUMBER)]


@pytest.mark.asyncio
async def test_stop_normalizes_both_numbers(client: AsyncClient, db: AsyncSession) -> None:
    # Twilio always sends E.164, but the ledger must key on a canonical form so a
    # differently formatted number can still be matched at send time.
    resp = await client.post(
        "/api/v1/sms/inbound",
        data={"From": "(425) 555-0100", "To": "425-555-9999", "Body": "STOP"},
    )
    assert resp.status_code == 200
    assert await _opt_outs(db) == [(CUSTOMER_NUMBER, AVANSA_NUMBER)]


@pytest.mark.asyncio
async def test_repeated_stop_is_idempotent(client: AsyncClient, db: AsyncSession) -> None:
    for _ in range(3):
        resp = await client.post(
            "/api/v1/sms/inbound",
            data={"From": CUSTOMER_NUMBER, "To": AVANSA_NUMBER, "Body": "STOP"},
        )
        assert resp.status_code == 200

    assert await _opt_outs(db) == [(CUSTOMER_NUMBER, AVANSA_NUMBER)]


@pytest.mark.asyncio
async def test_stop_without_to_number_opts_out_of_everything(
    client: AsyncClient, db: AsyncSession
) -> None:
    # No `To` means we can't tell which number they texted. The safe reading is
    # the broadest one — never a silently narrow opt-out.
    resp = await client.post("/api/v1/sms/inbound", data={"From": CUSTOMER_NUMBER, "Body": "STOP"})
    assert resp.status_code == 200
    assert await _opt_outs(db) == [(CUSTOMER_NUMBER, ALL_SENDING_NUMBERS)]


@pytest.mark.asyncio
async def test_stop_from_unparseable_number_records_nothing(
    client: AsyncClient, db: AsyncSession
) -> None:
    resp = await client.post(
        "/api/v1/sms/inbound", data={"From": "not-a-phone", "To": AVANSA_NUMBER, "Body": "STOP"}
    )
    # Still a 200 + TwiML — Twilio retries non-2xx, and there's nothing to retry.
    assert resp.status_code == 200
    assert await _opt_outs(db) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("keyword", ["START", "start", "YES", "unstop"])
async def test_start_keywords_clear_opt_out(
    client: AsyncClient, db: AsyncSession, keyword: str
) -> None:
    db.add(SmsOptOut(phone=CUSTOMER_NUMBER, from_number=AVANSA_NUMBER))
    await db.flush()

    resp = await client.post(
        "/api/v1/sms/inbound",
        data={"From": "425-555-0100", "To": AVANSA_NUMBER, "Body": keyword},
    )
    assert resp.status_code == 200
    assert "opted back in" in resp.text.lower()
    assert await _opt_outs(db) == []


@pytest.mark.asyncio
async def test_start_clears_a_wildcard_opt_out(client: AsyncClient, db: AsyncSession) -> None:
    # An opt-out recorded before we knew the sending number must still be
    # clearable by a START to a specific number.
    db.add(SmsOptOut(phone=CUSTOMER_NUMBER, from_number=ALL_SENDING_NUMBERS))
    await db.flush()

    resp = await client.post(
        "/api/v1/sms/inbound",
        data={"From": CUSTOMER_NUMBER, "To": AVANSA_NUMBER, "Body": "START"},
    )
    assert resp.status_code == 200
    assert await _opt_outs(db) == []


@pytest.mark.asyncio
async def test_start_leaves_other_numbers_opted_out(client: AsyncClient, db: AsyncSession) -> None:
    # Opting back in with one business's number must not resubscribe the customer
    # to a different number they separately said STOP to.
    other_number = "+14255558888"
    db.add(SmsOptOut(phone=CUSTOMER_NUMBER, from_number=AVANSA_NUMBER))
    db.add(SmsOptOut(phone=CUSTOMER_NUMBER, from_number=other_number))
    await db.flush()

    resp = await client.post(
        "/api/v1/sms/inbound",
        data={"From": CUSTOMER_NUMBER, "To": AVANSA_NUMBER, "Body": "START"},
    )
    assert resp.status_code == 200
    assert await _opt_outs(db) == [(CUSTOMER_NUMBER, other_number)]


@pytest.mark.asyncio
async def test_start_with_no_existing_opt_out_is_a_noop(
    client: AsyncClient, db: AsyncSession
) -> None:
    resp = await client.post(
        "/api/v1/sms/inbound",
        data={"From": CUSTOMER_NUMBER, "To": AVANSA_NUMBER, "Body": "START"},
    )
    assert resp.status_code == 200
    assert "opted back in" in resp.text.lower()
    assert await _opt_outs(db) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("keyword", ["HELP", "info"])
async def test_help_replies_without_changing_opt_out(
    client: AsyncClient, db: AsyncSession, keyword: str
) -> None:
    resp = await client.post(
        "/api/v1/sms/inbound",
        data={"From": CUSTOMER_NUMBER, "To": AVANSA_NUMBER, "Body": keyword},
    )
    assert resp.status_code == 200
    assert "stop" in resp.text.lower()
    assert await _opt_outs(db) == []


@pytest.mark.asyncio
async def test_unknown_body_is_acked_without_reply(client: AsyncClient, db: AsyncSession) -> None:
    # Conversational SMS is out of scope here — ack with an empty TwiML so the
    # carrier doesn't deliver a stray reply.
    resp = await client.post(
        "/api/v1/sms/inbound",
        data={"From": CUSTOMER_NUMBER, "To": AVANSA_NUMBER, "Body": "hello there"},
    )
    assert resp.status_code == 200
    assert resp.text == "<Response></Response>"
    assert await _opt_outs(db) == []


@pytest.mark.asyncio
async def test_empty_body_is_acked(client: AsyncClient, db: AsyncSession) -> None:
    resp = await client.post(
        "/api/v1/sms/inbound", data={"From": CUSTOMER_NUMBER, "To": AVANSA_NUMBER, "Body": ""}
    )
    assert resp.status_code == 200
    assert resp.text == "<Response></Response>"
    assert await _opt_outs(db) == []
