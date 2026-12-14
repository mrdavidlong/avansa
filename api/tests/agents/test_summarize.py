"""Tests for ensure_lead_summary freshness/force semantics.

We stub the LLM (``summarize_lead_conversation``) so the tests stay hermetic
and fast — what we're verifying is the decision logic in ``ensure_lead_summary``
(when to call the summarizer, when to skip), not the prompt itself.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from langchain_core.messages import AIMessage
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import summarize as summarize_mod
from app.agents.summarize import ensure_lead_summary
from app.core.config import settings
from app.models import Business, Conversation, Lead, Message

pytestmark = pytest.mark.asyncio


async def _seed_business(db: AsyncSession) -> Business:
    biz = Business(
        id=uuid.uuid4(),
        name="Test HVAC",
        vertical="hvac",
        timezone="America/Los_Angeles",
    )
    db.add(biz)
    await db.flush()
    return biz


async def _seed_lead_with_message(
    db: AsyncSession, message_offset: timedelta = timedelta(minutes=0)
) -> tuple[Lead, Message]:
    """Create a lead, conversation, and one customer message offset from 'now'.

    ``message_offset`` lets a test place the message before or after a known
    reference time (e.g. the summary timestamp) to exercise the freshness rule.
    """
    biz = await _seed_business(db)
    lead = Lead(business_id=biz.id, stage="new", intake_json={})
    db.add(lead)
    await db.flush()

    conv = Conversation(
        business_id=biz.id,
        lead_id=lead.id,
        channel="chat",
        status="open",
    )
    db.add(conv)
    await db.flush()

    msg = Message(
        conversation_id=conv.id,
        direction="in",
        sender_type="customer",
        body="My furnace is making a clicking noise.",
        created_at=datetime.now(timezone.utc) + message_offset,
    )
    db.add(msg)
    await db.flush()
    return lead, msg


async def test_generates_when_summary_missing(db: AsyncSession, monkeypatch) -> None:
    """No existing summary → call the LLM and persist the result."""
    lead, _ = await _seed_lead_with_message(db)
    calls = {"count": 0}

    async def fake_summarize(_db, _lead_id):
        calls["count"] += 1
        return "Customer reported a clicking furnace."

    monkeypatch.setattr(summarize_mod, "summarize_lead_conversation", fake_summarize)
    await ensure_lead_summary(db, lead)

    assert calls["count"] == 1
    assert lead.conversation_summary == "Customer reported a clicking furnace."
    assert lead.conversation_summary_updated_at is not None


async def test_skips_when_summary_fresh(db: AsyncSession, monkeypatch) -> None:
    """Existing summary newer than the latest message → no LLM call."""
    lead, _ = await _seed_lead_with_message(db, message_offset=timedelta(minutes=-10))
    lead.conversation_summary = "Already summarized."
    lead.conversation_summary_updated_at = datetime.now(timezone.utc)
    await db.flush()

    calls = {"count": 0}

    async def fake_summarize(_db, _lead_id):
        calls["count"] += 1
        return "Should not be used."

    monkeypatch.setattr(summarize_mod, "summarize_lead_conversation", fake_summarize)
    await ensure_lead_summary(db, lead)

    assert calls["count"] == 0
    assert lead.conversation_summary == "Already summarized."


async def test_regenerates_when_newer_message_arrives(
    db: AsyncSession, monkeypatch
) -> None:
    """Existing summary older than the latest message → regenerate."""
    # Place the message 5 minutes in the future relative to a summary we'll
    # stamp at 'now'.
    lead, _ = await _seed_lead_with_message(db, message_offset=timedelta(minutes=5))
    lead.conversation_summary = "Old partial summary."
    lead.conversation_summary_updated_at = datetime.now(timezone.utc) - timedelta(
        minutes=1
    )
    await db.flush()

    async def fake_summarize(_db, _lead_id):
        return "Refreshed summary with post-booking content."

    monkeypatch.setattr(summarize_mod, "summarize_lead_conversation", fake_summarize)
    await ensure_lead_summary(db, lead)

    assert lead.conversation_summary == "Refreshed summary with post-booking content."


async def test_force_overwrites_fresh_summary(db: AsyncSession, monkeypatch) -> None:
    """force=True regenerates even when the existing summary is fresh."""
    lead, _ = await _seed_lead_with_message(db, message_offset=timedelta(minutes=-10))
    lead.conversation_summary = "Mid-call partial."
    lead.conversation_summary_updated_at = datetime.now(timezone.utc)
    await db.flush()

    async def fake_summarize(_db, _lead_id):
        return "End-of-call canonical summary."

    monkeypatch.setattr(summarize_mod, "summarize_lead_conversation", fake_summarize)
    await ensure_lead_summary(db, lead, force=True)

    assert lead.conversation_summary == "End-of-call canonical summary."


async def test_skips_when_summarizer_returns_none(
    db: AsyncSession, monkeypatch
) -> None:
    """If summarize_lead_conversation returns None (e.g. empty transcript),
    don't overwrite an existing summary or set the timestamp."""
    lead, _ = await _seed_lead_with_message(db)
    lead.conversation_summary = "Existing summary."
    original_stamp = datetime.now(timezone.utc) - timedelta(hours=1)
    lead.conversation_summary_updated_at = original_stamp
    await db.flush()

    async def fake_summarize(_db, _lead_id):
        return None

    monkeypatch.setattr(summarize_mod, "summarize_lead_conversation", fake_summarize)
    await ensure_lead_summary(db, lead, force=True)

    assert lead.conversation_summary == "Existing summary."
    assert lead.conversation_summary_updated_at == original_stamp


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        pytest.param("Furnace clicks.", "Furnace clicks.", id="plain-text"),
        pytest.param(
            [{"type": "thinking", "thinking": "hmm"}, {"type": "text", "text": "Furnace clicks."}],
            "Furnace clicks.",
            id="claude-list-with-thinking",
        ),
        pytest.param("", None, id="empty-means-no-summary"),
    ],
)
async def test_summary_uses_background_model_and_reads_any_reply(
    db: AsyncSession, monkeypatch, content, expected
) -> None:
    """The recap runs on the cheaper background model, not web chat's, and reads both
    plain replies and Claude's lists, which used to crash it."""
    lead, _ = await _seed_lead_with_message(db)
    models_used: list[str | None] = []

    class FakeModel:
        """Answers every request with ``content``."""

        async def ainvoke(self, _messages):
            return AIMessage(content=content)

    def fake_build(model=None):
        models_used.append(model)
        return FakeModel()

    monkeypatch.setattr(summarize_mod, "_build_llm", fake_build)

    assert await summarize_mod.summarize_lead_conversation(db, lead.id) == expected
    assert models_used == [settings.background_model]
