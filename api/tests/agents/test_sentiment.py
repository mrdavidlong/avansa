"""Tests for conversation sentiment scoring.

We stub the LLM (``score_conversation_sentiment``) so these stay hermetic and
fast — what's under test is the decision logic in
``ensure_conversation_sentiment`` (when to score, when to skip) and the
state_json write, not the prompt itself.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import sentiment as sentiment_mod
from app.agents.sentiment import (
    SENTIMENT_PROMPT_VERSION,
    STATE_KEY,
    ConversationSentiment,
    ensure_conversation_sentiment,
)

# Bound at import time, so this stays the *real* function even while the
# autouse conftest fixture is stubbing the module attribute.
from app.agents.sentiment import score_conversation_sentiment as _real_scorer
from app.models import Business, Conversation, Message

pytestmark = pytest.mark.asyncio


async def _seed_conversation(
    db: AsyncSession,
    message_offset: timedelta = timedelta(minutes=0),
    state_json: dict | None = None,
    with_message: bool = True,
) -> Conversation:
    """Create a business + conversation, optionally with one customer message.

    ``message_offset`` places the message before or after 'now' so a test can
    exercise the freshness rule against a stored sentiment stamp.
    """
    biz = Business(
        id=uuid.uuid4(),
        name="Test HVAC",
        vertical="hvac",
        timezone="America/Los_Angeles",
    )
    db.add(biz)
    await db.flush()

    conv = Conversation(
        business_id=biz.id,
        channel="chat",
        status="open",
        state_json=state_json if state_json is not None else {},
    )
    db.add(conv)
    await db.flush()

    if with_message:
        db.add(
            Message(
                conversation_id=conv.id,
                direction="in",
                sender_type="customer",
                body="Nobody has called me back in two days.",
                created_at=datetime.now(timezone.utc) + message_offset,
            )
        )
        await db.flush()
    return conv


def _stored(
    label: str,
    score: int,
    reason: str,
    updated_at: str | None = None,
    prompt_version: int | None = SENTIMENT_PROMPT_VERSION,
) -> dict:
    """Build a cached sentiment blob as ``ensure_conversation_sentiment`` writes it.

    ``prompt_version`` defaults to the current one so a test exercising the
    *timestamp* freshness rule isn't silently rescored by the version rule
    instead. Pass an older int (or None, for a pre-versioning blob) to exercise
    the version rule on purpose.
    """
    blob = {
        "label": label,
        "score": score,
        "reason": reason,
        "updated_at": updated_at
        if updated_at is not None
        else datetime.now(timezone.utc).isoformat(),
    }
    if prompt_version is not None:
        blob["prompt_version"] = prompt_version
    return blob


def _stub_scorer(monkeypatch, result, counter: dict | None = None):
    """Replace the LLM-backed scorer with a canned result, counting calls."""

    async def _fake(_db, _conversation_id):
        if counter is not None:
            counter["count"] += 1
        return result

    monkeypatch.setattr(sentiment_mod, "score_conversation_sentiment", _fake)


async def test_scores_when_missing(db: AsyncSession, monkeypatch) -> None:
    """No stored sentiment → score and persist every key."""
    conv = await _seed_conversation(db)
    calls = {"count": 0}
    _stub_scorer(
        monkeypatch,
        ConversationSentiment(
            sentiment="negative", score=18, reason="Customer said nobody called back."
        ),
        calls,
    )

    await ensure_conversation_sentiment(db, conv)

    assert calls["count"] == 1
    stored = conv.state_json[STATE_KEY]
    assert stored["label"] == "negative"
    assert stored["score"] == 18
    assert stored["reason"] == "Customer said nobody called back."
    assert stored["prompt_version"] == SENTIMENT_PROMPT_VERSION
    assert stored["updated_at"] is not None


@pytest.mark.parametrize(
    ("label", "score"),
    [("positive", 92), ("neutral", 50), ("negative", 30)],
)
async def test_all_labels_round_trip(db: AsyncSession, monkeypatch, label: str, score: int) -> None:
    """Every label the model may emit survives the write/read round trip."""
    conv = await _seed_conversation(db)
    _stub_scorer(
        monkeypatch,
        ConversationSentiment(sentiment=label, score=score, reason="Because."),
    )

    await ensure_conversation_sentiment(db, conv)

    assert conv.sentiment == conv.state_json[STATE_KEY]
    assert conv.sentiment["label"] == label
    assert conv.sentiment["score"] == score


async def test_preserves_existing_state_json_keys(db: AsyncSession, monkeypatch) -> None:
    """Writing sentiment must not clobber the booking tools' state keys.

    Regression guard for the shared-column risk: booking_tools writes
    last_offered_slots / last_availability_intent into the same JSONB blob.
    """
    booking_state = {
        "last_offered_slots": [{"start": "2026-07-29T09:00:00Z"}],
        "last_availability_intent": {"service_name": "Tune-up"},
    }
    conv = await _seed_conversation(db, state_json=dict(booking_state))
    _stub_scorer(
        monkeypatch,
        ConversationSentiment(sentiment="positive", score=80, reason="Booked happily."),
    )

    await ensure_conversation_sentiment(db, conv)

    assert conv.state_json["last_offered_slots"] == booking_state["last_offered_slots"]
    assert conv.state_json["last_availability_intent"] == booking_state["last_availability_intent"]
    assert conv.state_json[STATE_KEY]["label"] == "positive"


async def test_skips_when_fresh(db: AsyncSession, monkeypatch) -> None:
    """Stored sentiment newer than the latest message → no LLM call."""
    conv = await _seed_conversation(
        db,
        message_offset=timedelta(minutes=-10),
        state_json={STATE_KEY: _stored("neutral", 50, "Already scored.")},
    )
    calls = {"count": 0}
    _stub_scorer(
        monkeypatch,
        ConversationSentiment(sentiment="positive", score=99, reason="Should not run."),
        calls,
    )

    await ensure_conversation_sentiment(db, conv)

    assert calls["count"] == 0
    assert conv.state_json[STATE_KEY]["reason"] == "Already scored."


async def test_rescores_when_newer_message_arrives(db: AsyncSession, monkeypatch) -> None:
    """A message newer than the stored stamp → rescore.

    This is the 'customer books, then keeps talking and sours' case: the score
    captured mid-conversation must not be the one an owner sees afterwards.
    """
    conv = await _seed_conversation(
        db,
        message_offset=timedelta(minutes=5),
        state_json={
            STATE_KEY: _stored(
                "positive",
                85,
                "Booked without friction.",
                updated_at=(datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
            )
        },
    )
    _stub_scorer(
        monkeypatch,
        ConversationSentiment(sentiment="negative", score=22, reason="Complained after booking."),
    )

    await ensure_conversation_sentiment(db, conv)

    assert conv.state_json[STATE_KEY]["label"] == "negative"
    assert conv.state_json[STATE_KEY]["score"] == 22


async def test_force_overrides_freshness(db: AsyncSession, monkeypatch) -> None:
    """force=True rescores even when the stored read is fresh."""
    conv = await _seed_conversation(
        db,
        message_offset=timedelta(minutes=-10),
        state_json={STATE_KEY: _stored("neutral", 50, "Mid-call partial.")},
    )
    _stub_scorer(
        monkeypatch,
        ConversationSentiment(sentiment="positive", score=88, reason="Ended well."),
    )

    await ensure_conversation_sentiment(db, conv, force=True)

    assert conv.state_json[STATE_KEY]["reason"] == "Ended well."


async def test_no_write_when_scorer_returns_none(db: AsyncSession, monkeypatch) -> None:
    """Empty transcript / failed call → leave any stored value untouched."""
    existing = {STATE_KEY: _stored("positive", 80, "Earlier read.")}
    conv = await _seed_conversation(db, state_json=dict(existing))
    _stub_scorer(monkeypatch, None)

    await ensure_conversation_sentiment(db, conv, force=True)

    assert conv.state_json[STATE_KEY] == existing[STATE_KEY]


async def test_scoring_does_not_bump_updated_at(db: AsyncSession, monkeypatch) -> None:
    """Scoring must not look like customer activity.

    The inbox is ordered by ``updated_at``, so if the sentiment write let
    TimestampMixin's onupdate fire, simply opening a conversation would jump it
    to the top of the owner's inbox — reordering the list just by reading it.
    """
    conv = await _seed_conversation(db)
    before = conv.updated_at
    _stub_scorer(
        monkeypatch,
        ConversationSentiment(sentiment="positive", score=77, reason="Went fine."),
    )

    await ensure_conversation_sentiment(db, conv)

    assert conv.state_json[STATE_KEY]["score"] == 77, "sentiment should still be written"
    assert conv.updated_at == before, "scoring must not touch updated_at"


async def test_greeting_only_conversation_is_not_scored(db: AsyncSession) -> None:
    """A thread where only the AI spoke has no customer sentiment to measure.

    Every conversation opens with the receptionist's greeting, so a visitor who
    loaded the widget and left still has a non-empty transcript. Without this
    guard the model returns a plausible-looking "neutral 50" for every one of
    them, which buries the conversations that actually went wrong.
    """
    conv = await _seed_conversation(db, with_message=False)
    db.add(
        Message(
            conversation_id=conv.id,
            direction="out",
            sender_type="ai",
            body="Hi! I'm Avansa, your AI receptionist. What can I help you with?",
        )
    )
    await db.flush()

    assert await _real_scorer(db, conv.id) is None
    assert conv.sentiment is None


async def test_no_messages_leaves_state_empty(db: AsyncSession) -> None:
    """A conversation with no messages scores to nothing and stays clean.

    Exercises the *real* scorer: build_transcript returns None and it bails
    before constructing any LLM client, so this stays hermetic and proves the
    empty-transcript guard actually short-circuits.
    """
    conv = await _seed_conversation(db, with_message=False)

    assert await _real_scorer(db, conv.id) is None
    assert conv.sentiment is None


async def test_unparseable_stamp_triggers_rescore(db: AsyncSession, monkeypatch) -> None:
    """A corrupt updated_at must rescore rather than raise."""
    conv = await _seed_conversation(
        db,
        message_offset=timedelta(minutes=-10),
        state_json={
            STATE_KEY: _stored("neutral", 50, "Legacy blob.", updated_at="not-a-timestamp")
        },
    )
    _stub_scorer(
        monkeypatch,
        ConversationSentiment(sentiment="positive", score=75, reason="Rescored."),
    )

    await ensure_conversation_sentiment(db, conv)

    assert conv.state_json[STATE_KEY]["reason"] == "Rescored."


async def test_score_out_of_range_is_rejected() -> None:
    """The 0-100 bound is enforced by the schema, so a bad model can't persist."""
    with pytest.raises(ValueError):
        ConversationSentiment(sentiment="positive", score=140, reason="Too high.")


@pytest.mark.parametrize(
    "stale_version",
    [
        pytest.param(SENTIMENT_PROMPT_VERSION - 1, id="older-version"),
        pytest.param(None, id="pre-versioning-blob"),
    ],
)
async def test_prompt_version_mismatch_triggers_rescore(
    db: AsyncSession, monkeypatch, stale_version: int | None
) -> None:
    """A blob scored by an older prompt must be rescored, not trusted.

    This is what retires labels the current prompt can no longer produce — the
    removed ``frustrated`` among them — without needing a data migration. Both
    an explicitly older version and a blob written before versioning existed
    (no key at all) must rescore.
    """
    conv = await _seed_conversation(
        db,
        message_offset=timedelta(minutes=-10),
        state_json={
            STATE_KEY: _stored(
                "frustrated", 12, "Scored by the retired prompt.", prompt_version=stale_version
            )
        },
    )
    calls = {"count": 0}
    _stub_scorer(
        monkeypatch,
        ConversationSentiment(sentiment="negative", score=25, reason="Rescored."),
        calls,
    )

    await ensure_conversation_sentiment(db, conv)

    assert calls["count"] == 1
    assert conv.state_json[STATE_KEY]["label"] == "negative"
    assert conv.state_json[STATE_KEY]["prompt_version"] == SENTIMENT_PROMPT_VERSION


async def test_retired_label_is_rejected_by_the_schema() -> None:
    """``frustrated`` can no longer be produced.

    Regression guard on the split: "the AI mishandled this" is now an explicit
    escalation on the conversation, not a sentiment label, and the scorer must
    not be able to reintroduce it.
    """
    with pytest.raises(ValueError):
        ConversationSentiment(sentiment="frustrated", score=12, reason="Retired label.")
