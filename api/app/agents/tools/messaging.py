"""Messaging and escalation tools for the agent runtime."""

from __future__ import annotations

import structlog
from langchain_core.tools import tool

from app.agents.context import current_business_id, db_session
from app.agents.tools.tool_logger import write_tool_log

log = structlog.get_logger()


@tool
async def handoff_to_human(reason: str) -> str:
    """Escalate this conversation to a human team member.

    Use when:
    - The customer is upset or frustrated.
    - The situation involves a complaint about past work.
    - The request is out of scope (commercial jobs, non-HVAC services, etc.).
    - You are uncertain and continuing could mislead the customer.

    Args:
        reason: A brief description of why escalation is needed.
    """
    db = db_session.get()
    business_id = current_business_id.get()

    await write_tool_log(
        db=db,
        business_id=business_id,
        tool_name="handoff_to_human",
        input_data={"reason": reason},
        output_data={"status": "escalated"},
    )

    log.info("agent.handoff_to_human", reason=reason)
    # "One business day" matches reality today — there's no push-notification
    # path to the owner on handoff (just a tool_logs row), so promising "one
    # business hour" sets the customer up to feel ghosted. Tighten this when
    # the owner-notification work lands.
    return (
        "Escalation recorded. Tell the customer: "
        "'I'll make sure a team member follows up with you shortly — "
        "typically within one business day. Is there anything else I can note for them?'"
    )
