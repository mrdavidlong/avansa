"""Unit tests for the SMS opt-out ledger and its enforcement inside send_sms.

The ledger is keyed on the (recipient, sending number) pair carriers enforce on,
so these tests focus on that scoping: which sending numbers a given opt-out
blocks, and that every ambiguity resolves toward not texting.

send_sms tests stub out Twilio by leaving creds unset, so nothing hits the
network — an allowed send returns skipped_no_creds, which is enough to prove the
opt-out gate let it through.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ALL_SENDING_NUMBERS, SmsOptOut
from app.services import sms as sms_service
from app.services.sms import (
    clear_opt_out,
    is_opted_out,
    record_opt_out,
    send_sms,
)

BUSINESS_NUMBER = "+14255559999"
OTHER_BUSINESS_NUMBER = "+14255558888"
CUSTOMER_NUMBER = "+14255550100"


# ── is_opted_out scoping ─────────────────────────────────────────


@pytest.mark.asyncio
async def test_not_opted_out_when_ledger_is_empty(db: AsyncSession) -> None:
    assert await is_opted_out(db, CUSTOMER_NUMBER, BUSINESS_NUMBER) is False


@pytest.mark.asyncio
async def test_opt_out_blocks_its_own_sending_number(db: AsyncSession) -> None:
    db.add(SmsOptOut(phone=CUSTOMER_NUMBER, from_number=BUSINESS_NUMBER))
    await db.flush()

    assert await is_opted_out(db, CUSTOMER_NUMBER, BUSINESS_NUMBER) is True


@pytest.mark.asyncio
async def test_opt_out_does_not_block_a_different_sending_number(db: AsyncSession) -> None:
    # The whole point of the per-number key: saying STOP to one business's number
    # must not silence a different business the customer never opted out of.
    db.add(SmsOptOut(phone=CUSTOMER_NUMBER, from_number=BUSINESS_NUMBER))
    await db.flush()

    assert await is_opted_out(db, CUSTOMER_NUMBER, OTHER_BUSINESS_NUMBER) is False


@pytest.mark.asyncio
async def test_wildcard_opt_out_blocks_every_sending_number(db: AsyncSession) -> None:
    db.add(SmsOptOut(phone=CUSTOMER_NUMBER, from_number=ALL_SENDING_NUMBERS))
    await db.flush()

    assert await is_opted_out(db, CUSTOMER_NUMBER, BUSINESS_NUMBER) is True
    assert await is_opted_out(db, CUSTOMER_NUMBER, OTHER_BUSINESS_NUMBER) is True


@pytest.mark.asyncio
async def test_unknown_sending_number_is_blocked_by_any_opt_out(db: AsyncSession) -> None:
    # We can't tell what we'd send from, so any standing opt-out wins.
    db.add(SmsOptOut(phone=CUSTOMER_NUMBER, from_number=BUSINESS_NUMBER))
    await db.flush()

    assert await is_opted_out(db, CUSTOMER_NUMBER, None) is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stored,queried",
    [
        ("+14255550100", "(425) 555-0100"),
        ("+14255550100", "425-555-0100"),
        ("+14255550100", "4255550100"),
        ("+14255550100", "1-425-555-0100"),
    ],
)
async def test_matching_is_phone_format_independent(
    db: AsyncSession, stored: str, queried: str
) -> None:
    db.add(SmsOptOut(phone=stored, from_number=ALL_SENDING_NUMBERS))
    await db.flush()

    assert await is_opted_out(db, queried, BUSINESS_NUMBER) is True


@pytest.mark.asyncio
async def test_unparseable_recipient_is_not_opted_out(db: AsyncSession) -> None:
    # send_sms rejects unparseable destinations itself; the ledger shouldn't
    # claim an opt-out it can't actually match.
    assert await is_opted_out(db, "not-a-phone", BUSINESS_NUMBER) is False


# ── record_opt_out / clear_opt_out ───────────────────────────────


@pytest.mark.asyncio
async def test_record_opt_out_is_idempotent(db: AsyncSession) -> None:
    assert await record_opt_out(db, CUSTOMER_NUMBER, BUSINESS_NUMBER) is True
    assert await record_opt_out(db, "(425) 555-0100", BUSINESS_NUMBER) is False

    rows = (await db.execute(select(SmsOptOut))).scalars().all()
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_record_opt_out_without_sender_uses_wildcard(db: AsyncSession) -> None:
    assert await record_opt_out(db, CUSTOMER_NUMBER, None) is True

    row = (await db.execute(select(SmsOptOut))).scalars().one()
    assert row.from_number == ALL_SENDING_NUMBERS


@pytest.mark.asyncio
async def test_record_opt_out_rejects_unparseable_number(db: AsyncSession) -> None:
    assert await record_opt_out(db, "not-a-phone", BUSINESS_NUMBER) is False
    assert (await db.execute(select(SmsOptOut))).scalars().all() == []


@pytest.mark.asyncio
async def test_clear_opt_out_removes_specific_and_wildcard_rows(db: AsyncSession) -> None:
    db.add(SmsOptOut(phone=CUSTOMER_NUMBER, from_number=BUSINESS_NUMBER))
    db.add(SmsOptOut(phone=CUSTOMER_NUMBER, from_number=ALL_SENDING_NUMBERS))
    db.add(SmsOptOut(phone=CUSTOMER_NUMBER, from_number=OTHER_BUSINESS_NUMBER))
    await db.flush()

    assert await clear_opt_out(db, CUSTOMER_NUMBER, BUSINESS_NUMBER) == 2

    remaining = (await db.execute(select(SmsOptOut.from_number))).scalars().all()
    assert remaining == [OTHER_BUSINESS_NUMBER]


@pytest.mark.asyncio
async def test_clear_opt_out_without_sender_clears_everything(db: AsyncSession) -> None:
    db.add(SmsOptOut(phone=CUSTOMER_NUMBER, from_number=BUSINESS_NUMBER))
    db.add(SmsOptOut(phone=CUSTOMER_NUMBER, from_number=OTHER_BUSINESS_NUMBER))
    await db.flush()

    assert await clear_opt_out(db, CUSTOMER_NUMBER, None) == 2
    assert (await db.execute(select(SmsOptOut))).scalars().all() == []


@pytest.mark.asyncio
async def test_clear_opt_out_on_empty_ledger_returns_zero(db: AsyncSession) -> None:
    assert await clear_opt_out(db, CUSTOMER_NUMBER, BUSINESS_NUMBER) == 0


# ── send_sms enforcement ─────────────────────────────────────────


@pytest.mark.asyncio
async def test_send_sms_refuses_an_opted_out_recipient(db: AsyncSession, monkeypatch) -> None:
    monkeypatch.setattr(sms_service.settings, "twilio_from_number", BUSINESS_NUMBER)
    db.add(SmsOptOut(phone=CUSTOMER_NUMBER, from_number=BUSINESS_NUMBER))
    await db.flush()

    result = await send_sms(db, CUSTOMER_NUMBER, "hello", customer_of=None)

    assert result.ok is False
    assert result.status == "opted_out"


@pytest.mark.asyncio
async def test_send_sms_refuses_opt_out_before_checking_creds(
    db: AsyncSession, monkeypatch
) -> None:
    # An opt-out is a policy decision, not a delivery detail: it must hold in dev
    # with Twilio unconfigured exactly as it does in prod. Without creds an
    # allowed send returns skipped_no_creds, so status proves which gate fired.
    monkeypatch.setattr(sms_service.settings, "twilio_account_sid", None)
    monkeypatch.setattr(sms_service.settings, "twilio_auth_token", None)
    monkeypatch.setattr(sms_service.settings, "twilio_from_number", None)
    db.add(SmsOptOut(phone=CUSTOMER_NUMBER, from_number=ALL_SENDING_NUMBERS))
    await db.flush()

    result = await send_sms(db, CUSTOMER_NUMBER, "hello", customer_of=None)

    assert result.status == "opted_out"


@pytest.mark.asyncio
async def test_send_sms_allows_a_recipient_who_opted_out_of_another_number(
    db: AsyncSession, monkeypatch
) -> None:
    monkeypatch.setattr(sms_service.settings, "twilio_account_sid", None)
    monkeypatch.setattr(sms_service.settings, "twilio_auth_token", None)
    monkeypatch.setattr(sms_service.settings, "twilio_from_number", BUSINESS_NUMBER)
    db.add(SmsOptOut(phone=CUSTOMER_NUMBER, from_number=OTHER_BUSINESS_NUMBER))
    await db.flush()

    result = await send_sms(db, CUSTOMER_NUMBER, "hello", customer_of=None)

    # Got past the opt-out gate and stopped at the (unset) credentials instead.
    assert result.status == "skipped_no_creds"


@pytest.mark.asyncio
async def test_send_sms_rejects_an_invalid_destination(db: AsyncSession) -> None:
    result = await send_sms(db, "not-a-phone", "hello", customer_of=None)

    assert result.ok is False
    assert result.status == "invalid_number"
