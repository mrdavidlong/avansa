"""Async context variables for the agent runtime.

Tools are module-level functions (required by LangGraph's @tool decorator) but
need access to the current DB session and business ID. We thread those values
through ContextVars so each async task sees its own values without any global
mutable state.

Usage in run_chat_turn / run_vapi_turn:

    token_db  = db_session.set(db)
    token_biz = current_business_id.set(business_id)
    token_conv = current_conversation_id.set(conversation_id)
    token_lock = tool_session_lock.set(asyncio.Lock())
    try:
        result = await agent.ainvoke(...)
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)
        tool_session_lock.reset(token_lock)
"""

import asyncio
import functools
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

# Set before every agent invocation; read inside tool functions.
db_session: ContextVar[AsyncSession] = ContextVar("agent_db_session")
current_business_id: ContextVar[str] = ContextVar("agent_business_id")
current_conversation_id: ContextVar[str] = ContextVar("agent_conversation_id")
current_source: ContextVar[str] = ContextVar("agent_source", default="web_chat")
# Sources where the customer reads our replies as text we wrote back to them
# (web chat, email), as opposed to a phone call: a booking link is pasted into
# the reply instead of texted, and there's no call to transfer.
TEXT_REPLY_SOURCES: tuple[str, ...] = ("web_chat", "email")
# The caller-ID number from the Vapi webhook (call.customer.number) on a phone
# call; None in web chat or when the caller's ID is blocked. Server-provided,
# never model-provided — see app.agents.tools.phone.resolve_customer_phone.
current_caller_number: ContextVar[str | None] = ContextVar("agent_caller_number", default=None)
# The live phone call's Vapi control URL (call.monitor.controlUrl), so a tool
# can ask Vapi to transfer the call (live transfer, app.agents.tools.transfer).
# None in web chat, or when the assistant has live call control turned off.
current_control_url: ContextVar[str | None] = ContextVar("agent_control_url", default=None)

# Guards the shared AsyncSession while a tool body runs. One lock per agent
# invocation — see serialize_session below.
tool_session_lock: ContextVar[asyncio.Lock | None] = ContextVar(
    "agent_tool_session_lock", default=None
)


def serialize_session[ToolReturn](
    func: Callable[..., Awaitable[ToolReturn]],
) -> Callable[..., Awaitable[ToolReturn]]:
    """Make a tool body an atomic unit of work against the turn's DB session.

    When the model emits several tool calls in one assistant message, LangGraph
    dispatches them concurrently (asyncio.gather) — but every tool reads the same
    AsyncSession out of `db_session`, and an AsyncSession is not safe for
    concurrent use. Two interleaved tool bodies either blow up outright
    ("This session is provisioning a new connection; concurrent operations are
    not permitted") or, worse, silently lose a write: one coroutine's flush can
    clear the unit-of-work bookkeeping for an attribute the other just set. That
    is how a `create_lead` + `get_availability` turn dropped the
    `conversations.state_json["last_offered_slots"]` write in production, which
    in turn blanked the next turn's booking state and made the agent claim a
    wide-open day was fully booked.

    Holding a per-turn lock for the whole body restores the invariant the tools
    were written against: only one of them touches the session at a time. They
    are all DB-bound, so serializing costs no meaningful latency.

    Runs unguarded when no lock is set — the Vapi webhook path executes exactly
    one tool per request (its own session), and tests call tools directly.
    """

    @functools.wraps(func)
    async def wrapper(*args: Any, **kwargs: Any) -> ToolReturn:
        lock = tool_session_lock.get()
        if lock is None:
            return await func(*args, **kwargs)
        async with lock:
            return await func(*args, **kwargs)

    return wrapper
