"""LangSmith traces are only useful if they can be filtered per tenant.

These tests assert the `config` passed to LangChain's `.ainvoke()` on both
agent-runtime entry points carries `business_id`/`conversation_id` in
`metadata` and a human-readable `run_name` — the BACKLOG #1 "tag traces so we
can filter by customer" follow-up. Not exercising real LangSmith network
calls; the LangChain Runnable interface just needs to receive the right
config shape, which the httpx/langsmith SDK reads from purely by env vars.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from langchain_core.messages import AIMessage
from sqlalchemy.ext.asyncio import AsyncSession

import app.agents.tools as tools_mod
from app.agents import graph as graph_mod
from app.models import Agent, Business, Conversation

pytestmark = pytest.mark.asyncio


async def _seed_conversation(db: AsyncSession) -> tuple[uuid.UUID, uuid.UUID]:
    business_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    db.add(
        Business(
            id=business_id, name="Test HVAC", vertical="hvac", timezone="America/Los_Angeles"
        )
    )
    db.add(
        Agent(
            business_id=business_id,
            type="concierge",
            tone="friendly_concise",
            use_knowledge=False,
            voice_agent_enabled=True,
        )
    )
    db.add(
        Conversation(
            id=conversation_id, business_id=business_id, channel="web", status="open"
        )
    )
    await db.flush()
    return business_id, conversation_id


async def test_run_chat_turn_tags_langsmith_trace_with_tenant_metadata(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    business_id, conversation_id = await _seed_conversation(db)
    captured: dict[str, Any] = {}

    class RecordingAgent:
        async def ainvoke(self, payload, config=None):
            captured["config"] = config
            return {"messages": [AIMessage(content="ok")]}

    monkeypatch.setattr(graph_mod, "_build_llm", lambda: object())
    monkeypatch.setattr(graph_mod, "create_react_agent", lambda **kwargs: RecordingAgent())

    await graph_mod.run_chat_turn(
        business_id=str(business_id),
        conversation_id=str(conversation_id),
        user_message="hi",
        prior_messages=[],
        db=db,
    )

    assert captured["config"] == {
        "run_name": "chat_turn",
        "metadata": {"business_id": str(business_id), "conversation_id": str(conversation_id)},
    }


async def test_run_vapi_tool_call_tags_langsmith_trace_with_tenant_metadata(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    business_id, conversation_id = await _seed_conversation(db)
    captured: dict[str, Any] = {}

    class RecordingTool:
        async def ainvoke(self, inputs, config=None):
            captured["config"] = config
            return "ok"

    monkeypatch.setattr(tools_mod, "search_knowledge", RecordingTool())

    await graph_mod.run_vapi_tool_call(
        business_id=str(business_id),
        conversation_id=str(conversation_id),
        tool_name="search_knowledge",
        tool_inputs={"query": "what are your hours"},
        db=db,
    )

    assert captured["config"] == {
        "run_name": "vapi_tool:search_knowledge",
        "metadata": {"business_id": str(business_id), "conversation_id": str(conversation_id)},
    }
