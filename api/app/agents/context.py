"""Async context variables for the agent runtime.

Tools are module-level functions (required by LangGraph's @tool decorator) but
need access to the current DB session and business ID. We thread those values
through ContextVars so each async task sees its own values without any global
mutable state.

Usage in run_chat_turn / run_vapi_turn:

    token_db  = db_session.set(db)
    token_biz = current_business_id.set(business_id)
    token_conv = current_conversation_id.set(conversation_id)
    try:
        result = await agent.ainvoke(...)
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)
"""

from contextvars import ContextVar

from sqlalchemy.ext.asyncio import AsyncSession

# Set before every agent invocation; read inside tool functions.
db_session: ContextVar[AsyncSession] = ContextVar("agent_db_session")
current_business_id: ContextVar[str] = ContextVar("agent_business_id")
current_conversation_id: ContextVar[str] = ContextVar("agent_conversation_id")
current_source: ContextVar[str] = ContextVar("agent_source", default="web_chat")
