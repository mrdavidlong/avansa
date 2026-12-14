"""Agent runtime — entry points for chat and Vapi surfaces.

Both surfaces share the same LangGraph ReAct agent and the same tool set.
The difference is how messages arrive and how results are persisted.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Literal
from uuid import UUID

import structlog
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.runnables import RunnableConfig
from langgraph.prebuilt import create_react_agent
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.agents.config import AgentConfigService
from app.agents.config.agent_config_service import current_time_line
from app.agents.context import (
    current_business_id,
    current_caller_number,
    current_control_url,
    current_conversation_id,
    current_source,
    db_session,
    tool_session_lock,
)
from app.agents.emergency import business_emergency_rules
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

# Most tokens one OpenAI reply may use.
_OPENAI_MAX_TOKENS = 1024
# Claude's limit is higher because its thinking counts toward it: at 1,024 a long
# think could use it all up and leave the customer without an answer.
_CLAUDE_MAX_TOKENS = 4096
# How hard each Claude model thinks before replying. Only models that accept the
# setting are listed; the rest use their default. Low suits short chat replies.
_CLAUDE_EFFORT: dict[str, Literal["low", "medium", "high"]] = {"claude-haiku-5-5": "low"}
# Claude discounts repeated text only where it's marked with this; OpenAI does it
# by itself. The text stays discounted for 5 minutes after each use.
_CLAUDE_PROMPT_CACHE = {"type": "ephemeral"}
# conversations.state_json key: what the agent has done in this chat, oldest first,
# as [{"tool": tool name, "result": what the tool told the agent}].
_ACTIONS_KEY = "completed_actions"
# Not remembered: the slots it found are already in the saved state, always up to date.
_AVAILABILITY_TOOL = "get_availability"
_KNOWLEDGE_TOOL = "search_knowledge"
# Keeps the note short: the newest actions matter, and a result's first words say what happened.
_MAX_ACTIONS = 20
_MAX_ACTION_RESULT_CHARS = 200
# Sent when the model finishes a turn with no text, e.g. it refused or ran out of room.
_EMPTY_REPLY_FALLBACK = (
    "Sorry, something went wrong on my end. Could you say that again in different words?"
)


def _availability_refinement_from_message(
    user_message: str,
    conversation: Conversation | None,
) -> tuple[str, str] | None:
    """Return (service_type, date_preference) for booking availability refinements.

    This is a deterministic safety net for web chat. The model is still allowed
    to call get_availability itself, but when the customer adds a scheduling
    constraint after slots were already offered, we pre-fetch so the model cannot
    answer from a stale partial slot list.
    """
    if conversation is None:
        return None

    state = conversation.state_json or {}
    last_slots = state.get("last_offered_slots") or []
    if not last_slots:
        return None

    service_type = last_slots[0].get("service_name")
    if not service_type:
        return None

    text = user_message.strip()
    lower = text.lower()

    # If the user is clearly accepting one of the displayed slots, let the
    # normal create_booking instruction handle it rather than fetching again.
    accepting_phrases = (
        "first one",
        "second one",
        "third one",
        "that one",
        "this one",
        "that works",
        "works for me",
        "book it",
        "let's do",
        "lets do",
    )
    if any(phrase in lower for phrase in accepting_phrases):
        return None

    # Around/close-to requests are refinements even when the anchor clock time
    # happens to match one of the previously offered slots. "Around 2pm" means
    # exact/before/after, not "book the old 2pm slot".
    from app.agents.tools.booking_tools import _exact_time_preference, _relative_time_direction

    if _relative_time_direction(text) == "near":
        return service_type, text

    # A bare time that exactly matches an offered slot is an acceptance, not a
    # refinement. A time not offered is a refinement, e.g. "4pm?".

    requested_time = _exact_time_preference(text)
    if requested_time is not None:
        offered_times = set()
        for slot in last_slots:
            offered_time = _exact_time_preference(str(slot.get("local_start_time", "")))
            if offered_time is not None:
                offered_times.add(offered_time)
        if requested_time in offered_times:
            return None
        return service_type, text

    refinement_phrases = (
        "latest",
        "last available",
        "last slot",
        "earliest",
        "first available",
        "first slot",
        "morning",
        "afternoon",
        "evening",
        "later",
        "earlier",
        "anything else",
        "any other",
        "what else",
        "more",
        "another",
        "different",
        "how about",
        "what about",
    )
    has_refinement = any(phrase in lower for phrase in refinement_phrases)

    # Day/date-only follow-ups after an availability offer should re-check too:
    # "Tuesday", "next Monday", "tomorrow", "June 23".
    has_date_hint = bool(
        re.search(
            r"\b(today|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday|next\s+\w+|"
            r"january|february|march|april|may|june|july|august|september|october|november|december|"
            r"\d{4}-\d{2}-\d{2})\b",
            lower,
        )
    )

    if has_refinement or has_date_hint:
        return service_type, text

    return None


def _format_near_time_availability_reply(user_message: str, availability_result: str) -> str | None:
    """Build a deterministic reply for around/close-to availability results."""
    if "Around/close-to request:" not in availability_result:
        return None

    from app.agents.tools.booking_tools import _exact_time_preference

    requested_time = _exact_time_preference(user_message)
    if requested_time is None:
        return None

    slot_matches = re.findall(
        r"^\s*\d+\.\s+([^,\n]+),\s+(.+?)\s+with\s+.+?(?:\s+\|\s+|$)",
        availability_result,
        flags=re.MULTILINE,
    )
    if not slot_matches:
        return None

    day_label = slot_matches[0][0]
    slot_labels = [time_label.strip() for _, time_label in slot_matches[:3]]
    requested_label = requested_time.strftime("%-I:%M %p")
    lines = [f"Here are the available slots around {requested_label} on {day_label}:"]
    lines.extend(f"- {label}" for label in slot_labels)
    lines.append("Would you like to book one of these times?")
    return "\n".join(lines)


def _format_near_time_reply_from_state(
    user_message: str, conversation: Conversation | None
) -> str | None:
    """Build a near-time reply from slots saved by a get_availability tool call."""
    if conversation is None:
        return None

    from app.agents.tools.booking_tools import _exact_time_preference

    requested_time = _exact_time_preference(user_message)
    if requested_time is None:
        return None

    state = conversation.state_json or {}
    intent = state.get("last_availability_intent") or {}
    if intent.get("relative_direction") != "near":
        return None

    slots = (state.get("last_offered_slots") or [])[:3]
    if not slots:
        return None

    day_label = None
    slot_labels = []
    for slot in slots:
        label = slot.get("label")
        if not isinstance(label, str) or ", " not in label:
            continue
        day, time_label = label.split(", ", 1)
        day_label = day_label or day
        slot_labels.append(time_label)

    if day_label is None or not slot_labels:
        return None

    requested_label = requested_time.strftime("%-I:%M %p")
    lines = [f"Here are the available slots around {requested_label} on {day_label}:"]
    lines.extend(f"- {label}" for label in slot_labels)
    lines.append("Would you like to book one of these times?")
    return "\n".join(lines)


def _is_claude(model_name: str) -> bool:
    """Whether ``model_name`` is an Anthropic model, e.g. "claude-haiku-5-5"."""
    return model_name.startswith("claude-")


def _build_llm(model: str | None = None) -> BaseChatModel:
    """Return a LangChain chat model, from the provider its name belongs to.

    The name decides ("claude-..." is Anthropic), not LLM_PROVIDER, because web chat
    and background work can use different providers (CHAT_LLM_PROVIDER).

    Args:
        model: Override the model name. Defaults to ``settings.chat_model`` so
            existing callers are unaffected. Other surfaces pass their own
            setting — sentiment scoring passes ``settings.background_model`` —
            so each can be tuned without ripple effects (tasks/lessons.md L3).
    """
    # Use the surface-specific `chat_model` property so the chat agent stays on
    # the higher-reasoning model even if voice has been switched to a cheaper /
    # lower-latency one (see config.Settings.voice_model vs chat_model).
    model_name = model or settings.chat_model
    if _is_claude(model_name):
        from langchain_anthropic import ChatAnthropic

        # No temperature: Claude 5 models reject the request if it's set.
        return ChatAnthropic(
            model=model_name,
            api_key=settings.anthropic_api_key,
            max_tokens=_CLAUDE_MAX_TOKENS,
            effort=_CLAUDE_EFFORT.get(model_name),
            # Covers the chat so far, so each round of tool calls re-reads it cheaply.
            model_kwargs={"cache_control": _CLAUDE_PROMPT_CACHE},
        )
    # Default: openai
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(
        model=model_name,
        api_key=settings.openai_api_key,
        temperature=0.5,
        max_tokens=_OPENAI_MAX_TOKENS,
    )


def _fixed_prompt(system_prompt: str, model_name: str) -> str | SystemMessage:
    """The unchanging instructions, marked for Claude's repeated-text discount.

    Claude reads tools, then this prompt, then the changing facts, so a mark here
    keeps the tools and instructions discounted from one customer message to the
    next. OpenAI needs no mark and gets the plain text.
    """
    if not _is_claude(model_name):
        return system_prompt
    return SystemMessage(
        content=[{"type": "text", "text": system_prompt, "cache_control": _CLAUDE_PROMPT_CACHE}]
    )


def _db_messages_to_langchain(db_messages: list[Message]) -> list[BaseMessage]:
    """Convert persisted Message ORM rows to LangChain message objects."""
    result: list[BaseMessage] = []
    for msg in db_messages:
        if msg.sender_type == "customer":
            result.append(HumanMessage(content=msg.body))
        elif msg.sender_type == "ai":
            result.append(AIMessage(content=msg.body))
        elif msg.sender_type == "owner":
            # A person on the team wrote this while they had taken over the
            # chat. Labeled so that, once handed back, the AI knows a human
            # said it and doesn't contradict what they promised.
            who = f"{msg.sender_name} from the team" if msg.sender_name else "A team member"
            result.append(AIMessage(content=f"[{who} wrote:] {msg.body}"))
        # Skip tool/system messages — they're in tool_logs.
    return result


def _extract_text(content: str | list) -> str:
    """Pull plain text out of an AIMessage content that may be a list of blocks.

    Returns "" when there's no text, e.g. a step that only thinks or calls a tool.
    """
    if isinstance(content, str):
        return content
    # Anthropic can return a list of content blocks.
    parts = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text":
            parts.append(block["text"])
        elif hasattr(block, "type") and block.type == "text":
            parts.append(block.text)
    return " ".join(parts).strip()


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
        prompt_lines.append(
            "- Last offered availability slots. These are not a complete list for the whole day. "
            "If the customer accepts one, call create_booking using the exact provider_id and start_time below. "
            "If they ask about a specific time not listed here, call get_availability again with the same date plus that exact time. "
            "If they ask for times close to a clock time or a little earlier/later, call get_availability again with the same date plus that relative request. "
            "If they ask for the earliest or first available slot on that day, call get_availability again with the same date plus earliest. "
            "If they ask for the latest or last available slot on that day, call get_availability again with the same date plus latest. "
            "If the previous request was latest/last and they ask about another day, carry that latest/last preference to the new day."
        )
        for idx, slot in enumerate(last_offered_slots[:6], 1):
            prompt_lines.append(
                f"  {idx}. {slot.get('label')} | service_type={slot.get('service_name')} | "
                f"provider_id={slot.get('provider_id')} | start_time={slot.get('start_time')}"
            )

    # The chat history holds only what was said. Without this, Claude saw its own "I've
    # asked the team", found no proof, and told the customer it hadn't (2026-12-13).
    actions = (conversation.state_json or {}).get(_ACTIONS_KEY) or []
    if actions:
        prompt_lines.append(
            "- Actions you already took earlier in this chat, with what each one returned. "
            "They really ran: don't repeat one without a new reason, and don't tell the "
            "customer it didn't happen or wasn't checked."
        )
        prompt_lines.extend(f"  - {a['tool']}: {a['result']}" for a in actions)

    if len(prompt_lines) == 1:
        return None
    return "\n".join(prompt_lines)


def _actions_taken(new_messages: list[BaseMessage]) -> list[dict[str, str]]:
    """What the agent did this turn, for the saved-state note on later turns.

    Args:
        new_messages: The messages this turn added.

    Returns:
        ``{"tool", "result"}`` per finished tool call, in order. Calls that crashed are
        left out; a tool that politely refused is kept, with its reason. A knowledge
        search keeps what was looked up, because its full text is long.
    """
    searches = {
        call["id"]: call["args"].get("query", "")
        for m in new_messages
        if isinstance(m, AIMessage)
        for call in m.tool_calls
        if call["name"] == _KNOWLEDGE_TOOL
    }
    actions: list[dict[str, str]] = []
    for m in new_messages:
        if not isinstance(m, ToolMessage) or m.status == "error" or m.name == _AVAILABILITY_TOOL:
            continue
        if m.name == _KNOWLEDGE_TOOL:
            result = f"looked up '{searches.get(m.tool_call_id, '')}' before you answered"
        else:
            result = " ".join(str(m.content).split())
        actions.append({"tool": m.name or "unknown", "result": result[:_MAX_ACTION_RESULT_CHARS]})
    return actions


def _comparable(text: str) -> str:
    """Lowercase ``text`` with plain quotes and single spaces, for matching wording."""
    return " ".join(text.replace("\u2019", "'").lower().split())


def _with_dropped_safety_words(
    reply: str, new_messages: list[BaseMessage], business: Business | None
) -> str:
    """Put back emergency safety words the agent wrote but the customer wouldn't see.

    The agent often writes the safety instruction ("If you smell gas, please leave the
    building now…") in the same step that alerts the team. Only the last message of a
    turn is sent, so that text was lost, and the agent, believing it had said it,
    didn't repeat it. Other text written alongside a tool call stays hidden: it's
    filler such as "let me check".

    Args:
        reply: The reply about to be sent.
        new_messages: The messages this turn added, the final reply included.
        business: Decides which emergencies and safety words apply; None means only
            the universal ones.

    Returns:
        ``reply``, starting with each safety instruction the agent wrote this turn
        that the reply itself doesn't contain.
    """
    written = _comparable(
        " ".join(_extract_text(m.content) for m in new_messages if isinstance(m, AIMessage))
    )
    dropped = [
        rule.safety
        for rule in business_emergency_rules(business)
        if rule.safety
        and _comparable(rule.safety) in written
        and _comparable(rule.safety) not in _comparable(reply)
    ]
    if dropped:
        log.info("agent.chat_turn_safety_words_restored", count=len(dropped))
    return "\n\n".join([*dropped, reply])


def _turn_token_usage(new_messages: list[BaseMessage]) -> dict[str, int]:
    """Add up the tokens the model used on one chat turn, for the cost log line.

    One customer message usually takes several model calls (one per round of tool
    calls, plus the reply), and each call re-sends the whole prompt. The provider
    charges less for input it has seen recently, so ``cached_input_tokens`` shows
    whether the prompt is really being reused (docs/BACKLOG.md #36).

    Args:
        new_messages: The messages this turn added. Must not include replayed
            history, which was paid for on earlier turns.

    Returns:
        ``model_calls``, ``input_tokens`` (cached ones included),
        ``cached_input_tokens`` and ``output_tokens``. Token counts are 0 when
        the provider reports no usage.
    """
    replies = [m for m in new_messages if isinstance(m, AIMessage)]
    usages = [m.usage_metadata for m in replies if m.usage_metadata]
    return {
        "model_calls": len(replies),
        "input_tokens": sum(u["input_tokens"] for u in usages),
        "cached_input_tokens": sum(
            (u.get("input_token_details") or {}).get("cache_read") or 0 for u in usages
        ),
        "output_tokens": sum(u["output_tokens"] for u in usages),
    }


async def run_chat_turn(
    *,
    business_id: str,
    conversation_id: str,
    user_message: str,
    prior_messages: list[Message],
    db: AsyncSession,
    source: str = "web_chat",
    channel_note: str | None = None,
) -> str:
    """Process one chat turn and return the AI reply text.

    `source` is the channel the tools see (`current_source`): "web_chat" for
    the widget, "email" for an email reply (Contacts M5). `channel_note` is
    extra instruction for that channel, appended to the system prompt (e.g.
    how to write an email); None for web chat.

    The caller (chat.py) is responsible for persisting the inbound and outbound
    Message rows before and after this call.

    State between turns is reconstructed from the Message history in DB —
    no LangGraph checkpointer needed for V1.
    """
    # Wall-clock start, reported as duration_ms on agent.chat_turn_complete.
    turn_started = time.perf_counter()
    # Two parts, kept apart to save money. `system_prompt` is the same for the
    # whole conversation; `turn_context` (the time, saved bookings, offered slots)
    # changes between messages. The provider discounts repeated text only up to
    # the first difference, so the changing part must stay out of `system_prompt`.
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
    if channel_note:
        system_prompt = f"{system_prompt}\n\n{channel_note}"

    # The business decides the time zone here and which tools to wire in below.
    try:
        business = await db.get(Business, UUID(business_id))
    except ValueError:
        business = None
    turn_context = current_time_line(business.timezone if business else None)
    if state_prompt:
        turn_context = f"{turn_context}\n\n{state_prompt}"

    try:
        conversation_uuid = UUID(conversation_id)
    except ValueError:
        conversation_uuid = None

    conversation = await db.get(Conversation, conversation_uuid) if conversation_uuid else None
    if conversation is not None:
        # Saved whole, so the dashboard and the eval judge see all the agent was told.
        conversation.system_prompt = f"{system_prompt}\n\n{turn_context}"
        await db.flush()

    # Set context variables so tools can access the DB session and IDs. The lock
    # keeps parallel tool calls (LangGraph fans out the tool calls in one
    # assistant message with asyncio.gather) off each other's toes on the shared
    # session — see context.serialize_session.
    token_db = db_session.set(db)
    token_biz = current_business_id.set(business_id)
    token_conv = current_conversation_id.set(conversation_id)
    token_src = current_source.set(source)
    token_lock = tool_session_lock.set(asyncio.Lock())

    try:
        # Skip booking tools when the owner has lead-capture-only mode enabled.
        mode = business_booking_mode(business)

        # Build fresh agent for this turn (cheap — just wires the graph).
        agent = create_react_agent(
            model=_build_llm(),
            tools=get_tools(mode=mode),
            prompt=_fixed_prompt(system_prompt, settings.chat_model),
        )

        # Reconstruct conversation history from DB messages, then append user turn.
        # The changing facts go before the history, not next to the newest message:
        # there, the agent skipped the "is it happening right now?" question on a gas
        # smell in 45 of 60 tries, against 12 of 40 here (2026-12-13). The discount
        # is the same either way.
        history = _db_messages_to_langchain(prior_messages)
        availability_refinement = None
        if mode == "calendar":
            availability_refinement = _availability_refinement_from_message(
                user_message, conversation
            )
        if availability_refinement is not None:
            from app.agents.tools import get_availability

            service_type, date_preference = availability_refinement
            availability_result = await get_availability.ainvoke(
                {
                    "service_type": service_type,
                    "date_preference": date_preference,
                }
            )
            deterministic_reply = _format_near_time_availability_reply(
                user_message, availability_result
            )
            if deterministic_reply is not None:
                log.info(
                    "agent.chat_turn_near_time_deterministic_reply",
                    business_id=business_id,
                    conversation_id=conversation_id,
                )
                return deterministic_reply
            # Joins the changing facts because Claude rejects system messages that
            # come after the chat has started.
            turn_context = (
                f"{turn_context}\n\n"
                "Fresh availability was fetched because the customer added booking "
                "availability details in their newest message. Answer using this result "
                "only; do not answer from older offered slots. If the customer asked for "
                "times around or close to a clock time, you MUST mention every numbered "
                "slot returned in this fresh result, up to three options.\n"
                f"{availability_result}"
            )
            if conversation is not None:
                conversation.system_prompt = f"{system_prompt}\n\n{turn_context}"
        lc_messages: list[BaseMessage] = [
            SystemMessage(content=turn_context),
            *history,
            HumanMessage(content=user_message),
        ]

        # Tags the LangSmith trace (when LANGCHAIN_TRACING_V2 is on) so runs
        # can be filtered by tenant/conversation instead of scrolling one flat list.
        run_config: RunnableConfig = {
            "run_name": "chat_turn",
            "metadata": {"business_id": business_id, "conversation_id": conversation_id},
        }
        result = await agent.ainvoke({"messages": lc_messages}, config=run_config)

        # Counted here, not at the log line below, because only messages added
        # after the replayed history were paid for on this turn.
        new_messages = result["messages"][len(lc_messages) :]
        token_usage = _turn_token_usage(new_messages)

        # The final message is always the last AIMessage in the result.
        final_message = result["messages"][-1]
        reply = _extract_text(final_message.content)
        if not reply:
            # A blank chat bubble looks broken, so ask the customer to try again.
            log.error(
                "agent.chat_turn_empty_reply",
                business_id=business_id,
                conversation_id=conversation_id,
                stop_reason=final_message.response_metadata.get("stop_reason"),
            )
            reply = _EMPTY_REPLY_FALLBACK

        if conversation is not None:
            deterministic_reply = _format_near_time_reply_from_state(user_message, conversation)
            if deterministic_reply is None:
                await db.flush()
                await db.refresh(conversation)
                deterministic_reply = _format_near_time_reply_from_state(user_message, conversation)
            if deterministic_reply is not None:
                log.info(
                    "agent.chat_turn_near_time_postprocessed_reply",
                    business_id=business_id,
                    conversation_id=conversation_id,
                )
                reply = deterministic_reply

        reply = _with_dropped_safety_words(reply, new_messages, business)

        actions = _actions_taken(new_messages)
        if conversation is not None and actions:
            # Re-read under a lock: an owner alert can save to the same column meanwhile.
            await db.flush()
            await db.refresh(conversation, with_for_update=True)
            state = dict(conversation.state_json or {})
            state[_ACTIONS_KEY] = [*(state.get(_ACTIONS_KEY) or []), *actions][-_MAX_ACTIONS:]
            conversation.state_json = state
            await db.flush()

        log.info(
            "agent.chat_turn_complete",
            business_id=business_id,
            conversation_id=conversation_id,
            reply_len=len(reply),
            duration_ms=round((time.perf_counter() - turn_started) * 1000),
            **token_usage,
        )
        return reply

    except Exception as exc:
        log.error("run_chat_turn.error", error=str(exc), exc_info=True)
        raise
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)
        tool_session_lock.reset(token_lock)
        current_source.reset(token_src)


async def run_vapi_tool_call(
    *,
    business_id: str,
    conversation_id: str,
    tool_name: str,
    tool_inputs: dict,
    db: AsyncSession,
    source: str = "vapi_inbound",
    caller_number: str | None = None,
    control_url: str | None = None,
) -> str:
    """Execute a single tool call dispatched by Vapi during a live call.

    Vapi manages its own LLM conversation; it calls our server only when a tool
    needs to run. We execute the tool and return the result string.

    ``caller_number`` is the caller-ID number from the webhook payload
    (``call.customer.number``), or None when caller ID is blocked. Tools use it
    when the caller says "this number" instead of reading one out.
    ``control_url`` is the call's Vapi live-control URL
    (``call.monitor.controlUrl``), which the live-transfer tool uses to have
    Vapi transfer the call.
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
        transfer_to_team,
        update_customer_contact,
        update_lead_change_request,
        update_lead_intake,
    )

    tool_map = {
        "search_knowledge": search_knowledge,
        "create_lead": create_lead,
        "update_lead_intake": update_lead_intake,
        "update_customer_contact": update_customer_contact,
        "update_lead_change_request": update_lead_change_request,
        "get_availability": get_availability,
        "create_booking": create_booking,
        "reschedule_booking": reschedule_booking,
        "cancel_booking": cancel_booking,
        "send_booking_link": send_booking_link,
        "handoff_to_human": handoff_to_human,
        "transfer_to_team": transfer_to_team,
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
    token_caller = current_caller_number.set(caller_number)
    token_control_url = current_control_url.set(control_url)

    try:
        run_config: RunnableConfig = {
            "run_name": f"vapi_tool:{tool_name}",
            "metadata": {"business_id": business_id, "conversation_id": conversation_id},
        }
        result = await tool_fn.ainvoke(tool_inputs, config=run_config)
        return str(result)
    except Exception as exc:
        log.error("vapi_tool_call.error", tool=tool_name, error=str(exc))
        return f"Tool error: {exc}"
    finally:
        db_session.reset(token_db)
        current_business_id.reset(token_biz)
        current_conversation_id.reset(token_conv)
        current_source.reset(token_src)
        current_caller_number.reset(token_caller)
        current_control_url.reset(token_control_url)
