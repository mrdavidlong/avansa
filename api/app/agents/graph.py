"""Agent runtime — entry points for chat and Vapi surfaces.

Both surfaces share the same LangGraph ReAct agent and the same tool set.
The difference is how messages arrive and how results are persisted.
"""

from __future__ import annotations

import structlog
from uuid import UUID
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langgraph.prebuilt import create_react_agent
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.agents.config import AgentConfigService
from app.agents.context import current_business_id, current_conversation_id, current_source, db_session
from app.agents.tools import get_tools
from app.core.config import settings
from app.models import (
    Booking,
    Business,
    Conversation,
    Message,
    business_booking_enabled,
    business_booking_mode,
)

log = structlog.get_logger()

_config_svc = AgentConfigService()


def _build_llm() -> BaseChatModel:
    """Return a LangChain chat model based on LLM_PROVIDER env var (default: openai)."""
    # Use the surface-specific `chat_model` property so the chat agent stays on
    # the higher-reasoning model even if voice has been switched to a cheaper /
    # lower-latency one (see config.Settings.voice_model vs chat_model).
    if settings.llm_provider == "anthropic":
        from langchain_anthropic import ChatAnthropic

        return ChatAnthropic(
            model=settings.chat_model,
            api_key=settings.anthropic_api_key,
            temperature=0.5,
            max_tokens=1024,
        )
    # Default: openai
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(
        model=settings.chat_model,
        api_key=settings.openai_api_key,
        temperature=0.5,
        max_tokens=1024,
    )


def _db_messages_to_langchain(db_messages: list[Message]) -> list[BaseMessage]:
    """Convert persisted Message ORM rows to LangChain message objects."""
    result: list[BaseMessage] = []
    for msg in db_messages:
        if msg.sender_type == "customer":
            result.append(HumanMessage(content=msg.body))
        elif msg.sender_type in ("ai", "owner"):
            result.append(AIMessage(content=msg.body))
        # Skip tool/system messages — they're in tool_logs.
    return result


def _extract_text(content: str | list) -> str:
    """Pull plain text out of an AIMessage content that may be a list of blocks."""
    if isinstance(content, str):
        return content
    # Anthropic can return a list of content blocks.
    parts = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text":
            parts.append(block["text"])
        elif hasattr(block, "type") and block.type == "text":
            parts.append(block.text)
    return " ".join(parts).strip() or str(content)


async def _build_conversation_state_prompt(
    *,
    business_id: str,
    conversation_id: str,
    db: AsyncSession,
) -> str | None:
    """Return durable DB state the model should not reinterpret from chat text."""
    from uuid import UUID
    from zoneinfo import ZoneInfo

    try:
        business_uuid = UUID(business_id)
        conversation_uuid = UUID(conversation_id)
    except ValueError:
        return None

    conversation = await db.get(Conversation, conversation_uuid)
    if conversation is None:
        return None

    prompt_lines = ["# Current conversation state"]

    business = await db.get(Business, business_uuid)
    tz_name = business.timezone if business else "America/Los_Angeles"

    if conversation.lead_id is not None:
        stmt = (
            select(Booking)
            .where(
                Booking.business_id == business_uuid,
                Booking.lead_id == conversation.lead_id,
                Booking.status == "scheduled",
            )
            .options(selectinload(Booking.service), selectinload(Booking.provider))
            .order_by(Booking.start_time.desc())
            .limit(1)
        )
        booking = (await db.execute(stmt)).scalar_one_or_none()
        if booking is not None:
            local_start = booking.start_time.astimezone(ZoneInfo(tz_name))
            service_name = booking.service.name if booking.service else "the requested service"
            provider_name = booking.provider.name if booking.provider else "the assigned provider"
            prompt_lines.extend(
                [
                    f"- This conversation already has a confirmed booking: booking_id={booking.id}.",
                    f"- Appointment: {service_name} on {local_start.strftime('%A %B %-d at %-I:%M %p')} with {provider_name}.",
                    "- If the customer says okay/thanks after this, acknowledge briefly. Do not say there was a booking issue unless a new tool call actually fails.",
                ]
            )

    last_offered_slots = (conversation.state_json or {}).get("last_offered_slots") or []
    if last_offered_slots:
        prompt_lines.append("- Last offered availability slots. If the customer accepts one, call create_booking using the exact provider_id and start_time below:")
        for idx, slot in enumerate(last_offered_slots[:6], 1):
            prompt_lines.append(
                f"  {idx}. {slot.get('label')} | service_type={slot.get('service_name')} | "
                f"provider_id={slot.get('provider_id')} | start_time={slot.get('start_time')}"
            )

    if len(prompt_lines) == 1:
        return None
    return "\n".join(prompt_lines)


async def run_chat_turn(
    *,
    business_id: str,
    conversation_id: str,
    user_message: str,
    prior_messages: list[Message],
    db: AsyncSession,
) -> str:
    """Process one chat turn and return the AI reply text.

    The caller (chat.py) is responsible for persisting the inbound and outbound
    Message rows before and after this call.

    State between turns is reconstructed from the Message history in DB —
    no LangGraph checkpointer needed for V1.
    """
    # Render system prompt fresh from DB config on each turn.
    try:
        system_prompt = await _config_svc.render_system_prompt(business_id, db)
    except Exception as exc:
        log.warning("run_chat_turn.prompt_render_failed", error=str(exc))
        system_prompt = (
            "You are a helpful AI receptionist. Greet customers, understand their "
            "service needs, and help them schedule an appointment."
        )

    state_prompt = await _build_conversation_state_prompt(
        business_id=business_id,
        conversation_id=conversation_id,
        db=db,
    )
    if state_prompt:
        system_prompt = f"{system_prompt}\n\n{state_prompt}"

    try:
        conversation_uuid = UUID(conversation_id)
    except ValueError:
        conversation_uuid = None

    conversation = await db.get(Conversation, conversation_uuid) if conversation_uuid else None
    if conversation is not None:
        conversation.system_prompt = system_prompt
        await db.flush()

    # Set context variables so tools can access the DB session and IDs.
    token_db = db_session.set(db)
    token_biz = current_business_id.set(business_id)
    token_conv = current_conversation_id.set(conversation_id)

    try:
        # Load the business once so we know which tools to wire in (skip
        # booking tools when the owner has lead-capture-only mode enabled).
        try:
            business_uuid = UUID(business_id)
            business = await db.get(Business, business_uuid)
        except ValueError:
            business = None
        mode = business_booking_mode(business)

        # Build fresh agent for this turn (cheap — just wires the graph).
        agent = create_react_agent(
            model=_build_llm(),
            tools=get_tools(mode=mode),
            prompt=system_prompt,
        )

        # Reconstruct conversation history from DB messages, then append user turn.
        lc_messages = _db_messages_to_langchain(prior_messages)
        lc_messages.append(HumanMessage(content=user_message))

        result = await agent.ainvoke({"messages": lc_messages})

        # The final message is always the last AIMessage in the result.
        final_message = result["messages"][-1]
        reply = _extract_text(final_message.content)

        log.info(
            "agent.chat_turn_complete",
            business_id=business_id,
            conversation_id=conversation_id,
            reply_len=len(reply),
        )
        return reply

    except Exception as exc:
        log.error("run_chat_turn.error", error=str(exc), exc_info=True)
        raise
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)


async def run_vapi_tool_call(
    *,
    business_id: str,
    conversation_id: str,
    tool_name: str,
    tool_inputs: dict,
    db: AsyncSession,
    source: str = "vapi_inbound",
) -> str:
    """Execute a single tool call dispatched by Vapi during a live call.

    Vapi manages its own LLM conversation; it calls our server only when a tool
    needs to run. We execute the tool and return the result string.
    """
    from app.agents.tools import (
        cancel_booking,
        create_booking,
        create_lead,
        get_availability,
        handoff_to_human,
        reschedule_booking,
        search_knowledge,
        send_booking_link,
        update_lead_change_request,
        update_lead_intake,
    )

    tool_map = {
        "search_knowledge": search_knowledge,
        "create_lead": create_lead,
        "update_lead_intake": update_lead_intake,
        "update_lead_change_request": update_lead_change_request,
        "get_availability": get_availability,
        "create_booking": create_booking,
        "reschedule_booking": reschedule_booking,
        "cancel_booking": cancel_booking,
        "send_booking_link": send_booking_link,
        "handoff_to_human": handoff_to_human,
    }

    tool_fn = tool_map.get(tool_name)
    if tool_fn is None:
        return f"Unknown tool: {tool_name}"

    # Defense in depth: if a stale Vapi assistant still has booking tools
    # exposed after the owner turned booking off, refuse to run them.
    booking_only_tools = {
        "get_availability",
        "create_booking",
        "reschedule_booking",
        "cancel_booking",
    }
    if tool_name in booking_only_tools:
        try:
            business_uuid = UUID(business_id)
            business = await db.get(Business, business_uuid)
        except ValueError:
            business = None
        if not business_booking_enabled(business):
            return (
                f"Tool '{tool_name}' is disabled for this business. "
                "Booking is turned off — capture the customer's preferred time "
                "via create_lead or update_lead_change_request instead."
            )

    token_db = db_session.set(db)
    token_biz = current_business_id.set(business_id)
    token_conv = current_conversation_id.set(conversation_id)
    token_src = current_source.set(source)

    try:
        result = await tool_fn.ainvoke(tool_inputs)
        return str(result)
    except Exception as exc:
        log.error("vapi_tool_call.error", tool=tool_name, error=str(exc))
        return f"Tool error: {exc}"
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)
        current_source.reset(token_src)
