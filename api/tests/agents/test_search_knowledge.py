"""Tests for search_knowledge's result text.

Regression for eval finding F4: the empty-result text told the model to "use
your general knowledge", and results that don't answer the question were
presented as plain context, so gpt-4o invented a repair warranty. Both texts
must now tell the model not to guess.
"""

from __future__ import annotations

import importlib
import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.context import current_business_id, db_session
from app.models import Business, KnowledgeChunk, KnowledgeSource

pytestmark = pytest.mark.asyncio

# app.agents.tools re-exports the tool under the module's own name, so the
# module (whose _embed is patched) is fetched by its dotted path.
search_knowledge_module = importlib.import_module("app.agents.tools.search_knowledge")

NO_GUESSING = "do not guess or make up policies, warranties, or prices"


@pytest.mark.parametrize("has_chunks", [False, True], ids=["empty-kb", "kb-with-chunks"])
async def test_result_text_forbids_guessing(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, has_chunks: bool
) -> None:
    """With or without matching chunks, the model is told not to improvise."""

    async def _no_embedding(query: str) -> None:
        return None

    monkeypatch.setattr(search_knowledge_module, "_embed", _no_embedding)

    business = Business(
        id=uuid.uuid4(), name="Test HVAC", vertical="hvac", timezone="America/Los_Angeles"
    )
    db.add(business)
    await db.flush()
    if has_chunks:
        source = KnowledgeSource(
            business_id=business.id, source_type="text", name="FAQ", status="ready"
        )
        db.add(source)
        await db.flush()
        db.add(KnowledgeChunk(source_id=source.id, content="We offer GreenSky financing."))
        await db.flush()

    token_db = db_session.set(db)
    token_biz = current_business_id.set(str(business.id))
    try:
        result = await search_knowledge_module.search_knowledge.ainvoke(
            {"query": "What warranty do you give?"}
        )
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)

    assert NO_GUESSING in result
    # A follow-up offer must be backed by a record, not just words.
    assert "Only promise a follow-up once it is recorded" in result
    assert "general knowledge" not in result
    assert ("GreenSky" in result) is has_chunks
