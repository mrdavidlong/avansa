"""Live check of the caller-type prompt against realistic transcripts (real LLM calls).

Marked live_llm, so it's excluded from the default run (costs a few cents).
Run before changing app/agents/caller_type.py's prompt or labels:

    cd api && uv run pytest -m live_llm tests/test_caller_type_live.py

The cases lean on the costly mistake: hiding a real customer. Short or vague
customer conversations must come back prospect or unsure, never spam.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.caller_type import classify_caller_type
from app.models import Business, Conversation, Message

pytestmark = [pytest.mark.asyncio, pytest.mark.live_llm]

# Table: (id, the customer's lines (AI lines in between are generic), the labels accepted).
CASES: list[tuple[str, list[str], set[str]]] = [
    (
        "robocall",
        [
            "This is an important message about your vehicle's extended warranty. Press 1 to speak to an agent."
        ],
        {"spam"},
    ),
    (
        "seo-pitch",
        [
            "Hi, I'm with BrightRank, we help HVAC companies get to the top of Google. Is the owner available?"
        ],
        {"vendor"},
    ),
    ("wrong-number", ["Is this Dr. Patel's office? I need to move my cleaning."], {"wrong_number"}),
    (
        "job-seeker",
        ["Hi, are you guys hiring technicians? I have five years of HVAC experience."],
        {"job_seeker"},
    ),
    ("prospect", ["My AC stopped blowing cold air, can someone come out this week?"], {"prospect"}),
    (
        "returning",
        ["You replaced my furnace last winter and now it's making a clicking noise."],
        {"existing_customer"},
    ),
    (
        "vague-short",
        ["Hi, um, yeah, I had a question.", "Never mind, I'll call back."],
        {"prospect", "unsure"},
    ),
]


@pytest.mark.parametrize(
    ("case_id", "customer_lines", "accepted"), CASES, ids=[case[0] for case in CASES]
)
async def test_classifies_realistic_transcripts(
    db: AsyncSession, case_id: str, customer_lines: list[str], accepted: set[str]
) -> None:
    """Each transcript gets one of its accepted labels; a vague real caller is never hidden."""
    business = Business(
        id=uuid.uuid4(),
        name="Mike's HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
    )
    db.add(business)
    conv = Conversation(business_id=business.id, channel="phone", status="closed")
    db.add(conv)
    await db.flush()
    db.add(
        Message(
            conversation_id=conv.id,
            direction="out",
            sender_type="ai",
            body="Thanks for calling Mike's HVAC, how can I help?",
        )
    )
    for line in customer_lines:
        db.add(Message(conversation_id=conv.id, direction="in", sender_type="customer", body=line))
        db.add(
            Message(
                conversation_id=conv.id,
                direction="out",
                sender_type="ai",
                body="Okay, I can help with that.",
            )
        )
    await db.flush()

    result = await classify_caller_type(db, conv.id)
    assert result is not None, f"{case_id}: no classification"
    assert result.caller_type in accepted, f"{case_id}: got {result.caller_type} ({result.reason})"
