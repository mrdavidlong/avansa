"""Live check of the AI's campaign drafts (real LLM call; marked live_llm, not run by default).

Run before changing app/agents/campaign_copy.py:

    cd api && uv run pytest -m live_llm tests/test_campaign_copy_live.py
"""

from __future__ import annotations

import re
import uuid

import pytest

from app.agents.campaign_copy import draft_campaign_copy
from app.models import Business

pytestmark = [pytest.mark.asyncio, pytest.mark.live_llm]


async def test_draft_is_short_plain_and_invents_nothing() -> None:
    """A tune-up reminder draft: subject under 60 characters, a body with no greeting
    or sign-off (added at send time), no markdown, and no made-up price or discount."""
    business = Business(
        id=uuid.uuid4(),
        name="Mike's HVAC",
        timezone="America/Los_Angeles",
        vertical="hvac",
        plan="standard",
    )
    draft = await draft_campaign_copy(business, "remind past customers it's furnace tune-up season")
    assert 0 < len(draft.subject) <= 60, draft.subject
    first_line = draft.body.strip().splitlines()[0].lower()
    assert not first_line.startswith(("hi", "hello", "dear")), draft.body
    assert "**" not in draft.body and "#" not in draft.body, draft.body
    assert not re.search(r"\$\d|\d+%\s*off", draft.body), draft.body
