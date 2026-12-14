"""AgentConfigService — builds system prompts and Vapi assistant JSON from DB config.

One source of truth in the database; two rendered outputs:
  1. System prompt string  →  injected into the LangGraph agent for chat turns.
  2. Vapi assistant JSON   →  pushed to Vapi Management API on explicit deploy.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
import jinja2
import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.emergency import business_emergency_rules
from app.core.config import settings
from app.models import (
    DEFAULT_BUSINESS_HOURS,
    Agent,
    Business,
    Provider,
    ServiceCatalogItem,
    business_booking_link_url,
    business_booking_mode,
    business_live_transfer,
    business_live_transfer_offered,
    business_live_transfer_person,
)

log = structlog.get_logger()

_TEMPLATE_DIR = Path(__file__).parent / "templates"
_jinja_env = jinja2.Environment(
    loader=jinja2.FileSystemLoader(str(_TEMPLATE_DIR)),
    autoescape=False,
    trim_blocks=True,
    lstrip_blocks=True,
)

_TONE_BLOCKS: dict[str, str] = {
    "friendly_concise": (
        "Friendly, calm, and efficient. Sound like a competent dispatcher who has "
        "helped hundreds of customers. Use contractions. Keep sentences short."
    ),
    "professional": (
        "Professional and precise. Clear, respectful, and focused on solving the "
        "customer's problem efficiently. Minimal small talk."
    ),
    "warm": (
        "Warm and empathetic. Make customers feel genuinely heard. A touch more "
        "conversational while staying efficient."
    ),
}

# Calendar order for settings_json.hours keys. JSONB doesn't preserve insertion
# order, so rendering keys as stored can list Sunday before Monday.
_WEEKDAY_ORDER: tuple[str, ...] = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)

_VAPI_VOICE_DEFAULTS = {
    "provider": "11labs",
    "voiceId": "sarah",
    "stability": 0.5,
    "similarityBoost": 0.75,
    "model": "eleven_turbo_v2_5",
}

# Deepgram suggests 20-50 keyterms; nova-3 rejects more than 500 tokens. 50
# short names and words stays well inside both.
_MAX_TRANSCRIBER_KEYTERMS = 50
# Service-name words too common to need boosting. Deepgram warns that boosting
# very common words can make it hear them where they weren't said. Number words
# and time units ("60 min", "one hour") matter most: callers say them while
# giving phone numbers and times, so boosting them risks garbling exactly those.
_KEYTERM_STOPWORDS = frozenset(
    {"a", "an", "and", "or", "the", "of", "for", "with", "to", "in", "on", "per"}
    | {"one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"}
    | {"min", "mins", "minute", "minutes", "hour", "hours", "day", "days"}
)
# Words shorter than this ("x", "&") aren't worth a keyterm slot.
_MIN_KEYTERM_WORD_LENGTH = 3
# Titles stripped from provider names so the bare name is boosted too:
# callers say "Esther Poon" as often as "Dr. Esther Poon".
_PROVIDER_NAME_TITLES = ("dr. ", "dr ", "doctor ")


def transcriber_keyterms(
    business_name: str, provider_names: list[str], service_names: list[str]
) -> list[str]:
    """Build the Deepgram keyterm list for one business's phone line.

    Deepgram's generic model mishears names it doesn't know ("Esther Poon" came
    through as "Asset points" and "Doctor Quinn", 2026-10-02) and short answers
    like "consultation" ("How's the patient"). Keyterm prompting tells it which
    words to expect. Built from the business's own data, so every vertical gets
    its own vocabulary without per-business setup.

    Order is priority: the business name, then provider names, then the words
    of each service name. Duplicates (case-insensitive) are dropped, and the
    list is cut at ``_MAX_TRANSCRIBER_KEYTERMS``.

    Args:
        business_name: The business's display name, e.g. "ACE Wellness".
        provider_names: Provider names as stored, e.g. "Dr. Esther Poon" or
            "Ava Monroe, RN". A trailing credential after a comma is dropped,
            and a "Dr."/"Doctor" title adds a second, bare-name keyterm.
        service_names: Service catalog names, e.g. "Acupuncture, New Patient".

    Returns:
        Keyterms, highest priority first. Names keep their capitalization;
        service words are lowercased, as Deepgram advises for common nouns.
    """
    candidates: list[str] = [business_name]
    for provider_name in provider_names:
        name = provider_name.split(",")[0].strip()
        candidates.append(name)
        for title in _PROVIDER_NAME_TITLES:
            if name.lower().startswith(title):
                candidates.append(name[len(title) :].strip())
                break
    for service_name in service_names:
        # Split on anything that isn't a letter, apostrophe, or hyphen, so
        # "Exam & Adjustment" and "(returning patient)" yield bare words while
        # "x-rays" stays whole.
        for word in re.split(r"[^\w'-]+", service_name.lower()):
            # Digits ("60", "2-hour") are skipped for the same reason as number words.
            if (
                len(word) >= _MIN_KEYTERM_WORD_LENGTH
                and word not in _KEYTERM_STOPWORDS
                and not any(char.isdigit() for char in word)
            ):
                candidates.append(word)

    keyterms: list[str] = []
    seen: set[str] = set()  # lowercased keyterms already kept
    for term in candidates:
        if term and term.lower() not in seen:
            seen.add(term.lower())
            keyterms.append(term)
    return keyterms[:_MAX_TRANSCRIBER_KEYTERMS]


@dataclass
class VapiDeployResult:
    vapi_assistant_id: str
    deployed_at: str


# The live-transfer tool as Vapi sees it (phone only). Keep in step with the
# transfer_to_team docstring in tools/transfer.py.
_TRANSFER_TO_TEAM_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "transfer_to_team",
        "description": (
            "Put the caller through to someone on the team, live. Use instead of "
            "handoff_to_human when the caller confirmed an emergency from your Emergencies "
            "list, or asked to speak to a person. Read any safety instruction first, and get "
            "their name and callback number first (in case nobody answers). If the result "
            "says a transfer isn't available, call handoff_to_human instead."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "reason": {
                    "type": "string",
                    "description": "What the team should know when they answer, a few words.",
                },
                "trigger": {
                    "type": "string",
                    "enum": ["emergency", "customer_requested"],
                    "description": (
                        "'emergency' for a confirmed emergency; 'customer_requested' when the "
                        "caller asked for a person."
                    ),
                },
                "customer_name": {"type": "string"},
                "customer_phone": {"type": "string"},
            },
            "required": ["reason", "trigger"],
        },
    },
}


def current_time_line(timezone: str | None) -> str:
    """The "Today is …" line that tells the web chat agent the current date and time.

    The agent needs it for "are you open now?", "can someone come this afternoon?"
    and greetings. Booking dates are still worked out by get_availability, not by
    the model (see concierge.j2). Phone calls get the same line from Vapi instead
    (render_vapi_assistant).

    Args:
        timezone: The business's IANA timezone name; None means Pacific time. An
            unknown name (it isn't checked when saved) is logged and also treated
            as Pacific, because a wrong setting must not stop the chat.

    Returns:
        e.g. "Today is Monday, December 14, 2026 at 8:05 AM."
    """
    default_zone = "America/Los_Angeles"
    try:
        zone = ZoneInfo(timezone or default_zone)
    except (ZoneInfoNotFoundError, ValueError):
        log.error("agent_config.unknown_timezone", timezone=timezone)
        zone = ZoneInfo(default_zone)
    now_local = datetime.now(zone)
    return f"Today is {now_local.strftime('%A, %B %-d, %Y at %-I:%M %p')}."


class AgentConfigService:
    """Renders agent configuration for both chat and Vapi surfaces."""

    async def _load_config(
        self, business_id: str, db: AsyncSession
    ) -> tuple[Business, Agent | None, list[ServiceCatalogItem]]:
        """Load business, concierge agent config, and service catalog in one shot."""
        biz_uuid = UUID(business_id)

        business = await db.get(Business, biz_uuid)
        if business is None:
            raise ValueError(f"Business {business_id} not found")

        agent_result = await db.execute(
            select(Agent)
            .where(
                Agent.business_id == biz_uuid,
                Agent.type == "concierge",
            )
            .order_by(Agent.updated_at.desc(), Agent.created_at.desc())
        )
        agent = agent_result.scalars().first()

        services_result = await db.execute(
            select(ServiceCatalogItem).where(ServiceCatalogItem.business_id == biz_uuid)
        )
        services = services_result.scalars().all()

        return business, agent, services

    def _hours_text(self, settings_json: dict[str, Any]) -> str:
        """Build a human-readable hours string from settings_json.

        Args:
            settings_json: The business settings; ``hours`` maps a period label
                (usually a lowercase weekday, but free-form labels like
                "Mon–Sat" are allowed) to ``{"open": "HH:MM", "close": "HH:MM"}``
                or a plain string.

        Returns:
            One line per period. Weekday keys come first in Monday→Sunday order;
            any other labels follow in their stored order.
        """
        hours = settings_json.get("hours", {}) or DEFAULT_BUSINESS_HOURS
        weekday_rank = {day: rank for rank, day in enumerate(_WEEKDAY_ORDER)}
        # sorted() is stable, so non-weekday labels (all ranked last) keep their order.
        ordered_periods = sorted(
            hours.items(), key=lambda item: weekday_rank.get(item[0].lower(), len(_WEEKDAY_ORDER))
        )
        lines = []
        for period, times in ordered_periods:
            if isinstance(times, dict):
                lines.append(
                    f"{period.title()}: {times.get('open', '?')}–{times.get('close', '?')}"
                )
            else:
                lines.append(f"{period.title()}: {times}")
        return "\n".join(lines) if lines else "Contact us for hours."

    async def _bookable_provider_names(self, business_id: UUID, db: AsyncSession) -> list[str]:
        """Return the names of the business's providers, alphabetically.

        In calendar mode these are the people get_availability books with, so the
        prompt lists them for "who can I see?" questions.
        """
        result = await db.execute(
            select(Provider.name).where(Provider.business_id == business_id).order_by(Provider.name)
        )
        return list(result.scalars().all())

    async def render_system_prompt(
        self, business_id: str, db: AsyncSession, for_vapi: bool = False
    ) -> str:
        """Render the Jinja2 concierge template into a system prompt string.

        The result holds only what stays the same for the whole conversation. The
        current time is left out on purpose: web chat sends it separately
        (``current_time_line``) and phone calls get it from Vapi, so the provider
        can reuse the long, unchanging prompt at its lower cached price.
        """
        business, agent, services = await self._load_config(business_id, db)

        tone = agent.tone if agent else "friendly_concise"
        tone_block = _TONE_BLOCKS.get(tone, _TONE_BLOCKS["friendly_concise"])

        location = business.settings_json.get("address", "")
        description = business.settings_json.get("description", "")
        hours_text = self._hours_text(business.settings_json)
        agent_instructions = agent.instructions if agent else None
        intake_instructions = agent.intake_instructions if agent else None

        booking_mode = business_booking_mode(business)
        # Only calendar mode books specific people; the other modes hand the
        # request to the team, so naming providers there would imply a booking.
        provider_names = (
            await self._bookable_provider_names(business.id, db)
            if booking_mode == "calendar"
            else []
        )

        template = _jinja_env.get_template("concierge.j2")
        return template.render(
            business=business,
            location=location,
            description=description,
            tone_block=tone_block,
            services=services,
            hours_text=hours_text,
            agent_instructions=agent_instructions,
            intake_instructions=intake_instructions,
            # Single source of truth for scheduling behavior — drives intake
            # step 5, the tool list, and the style rules. One of BOOKING_MODES;
            # see app.models.business_booking_mode.
            booking_mode=booking_mode,
            provider_names=provider_names,
            # The owner's actual scheduling URL (booking_link mode only; None
            # otherwise). Grounding the real URL in the prompt stops the model
            # from inventing a placeholder link in web chat — it copies this
            # exact value instead of guessing.
            booking_link_url=business_booking_link_url(business),
            # for_vapi distinguishes the channel: voice (phone) vs web chat. The
            # booking_link branch shares the booking link differently per channel —
            # texted on a call, shown inline in chat.
            is_voice=for_vapi,
            # What counts as an emergency here, each with its fixed safety
            # words (app.agents.emergency): universal rules plus the
            # business's own list or its vertical's defaults.
            emergency_rules=business_emergency_rules(business),
            # Phone only, and only when the owner turned it on (Settings → Team
            # & alerts), separately for emergencies and for "wants a person".
            # Whether it's allowed at this moment (after hours only) is
            # decided by the tool itself at call time.
            live_transfer=for_vapi and business_live_transfer_offered(business),
            live_transfer_emergency=for_vapi and business_live_transfer(business) != "off",
            live_transfer_person=for_vapi and business_live_transfer_person(business) != "off",
        )

    async def render_vapi_assistant(self, business_id: str, db: AsyncSession) -> dict[str, Any]:
        """Build a Vapi assistant JSON dict ready to POST/PATCH to the Vapi API."""
        business, agent, services = await self._load_config(business_id, db)

        voice_agent_enabled = agent.voice_agent_enabled if agent else True
        if voice_agent_enabled:
            raw_prompt = await self.render_system_prompt(business_id, db, for_vapi=True)
            biz_tz = business.timezone or "America/Los_Angeles"
            # VAPI resolves this Liquid expression fresh on every call — avoids stale dates.
            vapi_date = f'{{{{ "now" | date: "%A, %B %-d, %Y at %I:%M %p", "{biz_tz}" }}}}'
            system_prompt = f"Today is {vapi_date}.\n{raw_prompt}"
        else:
            system_prompt = (
                "The AI receptionist is paused for this business. Tell callers "
                "the AI receptionist is not available right now, ask them to leave "
                "a voicemail or call back later, and do not answer operational "
                "questions or book appointments."
            )
        s = business.settings_json

        # Allow voice override via settings_json.vapi_voice.
        voice = {**_VAPI_VOICE_DEFAULTS, **s.get("vapi_voice", {})}

        first_message = (
            agent.opening_message
            if voice_agent_enabled and agent and agent.opening_message
            else (
                f"You've reached {business.name}. The AI receptionist is currently "
                "paused. Please leave a voicemail or call back later."
            )
            if not voice_agent_enabled
            else f"Hi, you've reached {business.name}. How can I help you today?"
        )

        vapi_provider = "anthropic" if settings.llm_provider == "anthropic" else "openai"
        # Voice gets the lower-latency model per provider — voice is real-time
        # and first-token latency dominates UX. See config.Settings.voice_model.
        vapi_model = settings.voice_model

        # The scheduling mode drives which tools Vapi sees and the shape of
        # create_lead. graph.run_vapi_tool_call also refuses booking tools on the
        # server side in case a stale assistant config still exposes them.
        mode = business_booking_mode(business)
        booking_on = mode == "calendar"
        # preferred_time is collected only in "preferred_time" mode, where we
        # capture a time window but don't book it ourselves. "booking_link" must
        # NOT ask for a time — the customer self-schedules on the owner's link;
        # "none" just takes a message; "calendar" books a real slot instead.
        collect_preferred_time = mode == "preferred_time"

        create_lead_properties: dict[str, Any] = {
            "customer_name": {"type": "string"},
            "customer_phone": {"type": "string"},
            "service_type": {"type": "string"},
            "urgency": {
                "type": "string",
                "enum": ["normal", "emergency"],
                # Keep in step with create_lead's docstring (tools/lead_tools.py).
                "description": (
                    "'emergency' only when the caller confirmed a situation from the "
                    "Emergencies list in your instructions (this alerts the team right away "
                    "as urgent); otherwise 'normal'."
                ),
            },
            "address": {"type": "string"},
        }
        if collect_preferred_time:
            create_lead_properties["preferred_time"] = {
                "type": "string",
                "description": (
                    "Customer's preferred appointment window in their own words "
                    "(e.g. 'Tuesday afternoon', 'next Friday morning'). The "
                    "business will follow up to confirm a real time."
                ),
            }
        if booking_on:
            create_lead_description = (
                "Internal tool: save the customer's request immediately once you have their name, "
                "phone number, and the service they need. Do not wait until a slot "
                "is confirmed. Never tell the customer you created a lead, record, "
                "CRM entry, or lead ID; simply say you have their information."
            )
        elif collect_preferred_time:
            create_lead_description = (
                "Internal tool: save the customer's complete request. Wait until you have "
                "name, phone, service type, AND preferred_time before calling — the goal is "
                "a single complete record for the business to act on. Never tell the customer "
                "you created a lead, record, or CRM entry."
            )
        else:  # mode == "none" — pure message-taker, no preferred_time
            create_lead_description = (
                "Internal tool: save the customer's request once you have their name, "
                "phone number, and the service they need. Do not ask for or wait on a "
                "preferred time — the team follows up directly. Never tell the customer "
                "you created a lead, record, or CRM entry."
            )

        _tools: list[dict[str, Any]] = [
            {
                "type": "function",
                "function": {
                    "name": "create_lead",
                    "description": create_lead_description,
                    "parameters": {
                        "type": "object",
                        "properties": create_lead_properties,
                        "required": ["customer_name", "customer_phone", "service_type"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "update_lead_intake",
                    "description": (
                        "Internal tool: save additional intake details and a conversation summary "
                        "after gathering specifics from the customer (equipment type, age, symptoms, "
                        "warranty status, etc.). Call once you have the details — do not wait until "
                        "booking. Only include keys for questions the customer actually answered."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "lead_id": {
                                "type": "string",
                                "description": "The lead_id returned by create_lead.",
                            },
                            "intake_details": {
                                "type": "object",
                                "description": (
                                    "Key-value pairs of details the customer provided, e.g. "
                                    '{"furnace_age_years": 10, "symptom": "no heat"}. '
                                    "Only include keys for answers the customer actually gave. "
                                    "Omit if you only want to update the conversation_summary."
                                ),
                            },
                            "conversation_summary": {
                                "type": "string",
                                "description": (
                                    "Plain-English summary of the conversation for the technician: "
                                    "problem description, relevant details, and follow-up context."
                                ),
                            },
                        },
                        "required": ["lead_id"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "update_customer_contact",
                    "description": (
                        "Update the customer's contact info on file when they tell you it "
                        "changed (most often 'my number changed'), so future follow-ups reach "
                        "them. Do NOT use this when they just want a one-off message sent to a "
                        "different number — pass that number to send_booking_link instead. Only "
                        "include the fields the customer actually gave."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "phone": {
                                "type": "string",
                                "description": "The customer's new phone number.",
                            },
                            "name": {
                                "type": "string",
                                "description": "Corrected name, if they updated it.",
                            },
                            "email": {
                                "type": "string",
                                "description": "Corrected email, if they updated it.",
                            },
                        },
                    },
                },
            },
        ]

        # Booking tools — only exposed when the business has booking enabled.
        # When off, the agent should never offer specific times.
        booking_tools: list[dict[str, Any]] = [
            {
                "type": "function",
                "function": {
                    "name": "get_availability",
                    "description": (
                        "Get open appointment slots for a service on a given date. Call this "
                        "again whenever the customer asks about today, tomorrow, a specific "
                        "date, asks about an exact time not already offered, asks for the "
                        "earliest or latest slot on a day, asks for times close to a clock time, "
                        "or challenges the availability you already offered. For around/close-to "
                        "requests, offer every returned near-time option up to three: the exact "
                        "time when available, plus the nearest earlier and nearest later options."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "service_type": {"type": "string"},
                            "date_preference": {
                                "type": "string",
                                "description": (
                                    "Pass the customer's exact phrasing — e.g. 'today', 'next Friday', "
                                    "'tomorrow', 'this week', 'Monday at 4pm', 'earliest next Tuesday', "
                                    "'latest next Tuesday', 'around 2pm', 'a little earlier than 5pm'. Do NOT resolve "
                                    "or compute the date yourself; the booking system always knows the current date."
                                ),
                            },
                            "provider_name": {
                                "type": "string",
                                "description": (
                                    "Only when the caller asks for a specific team member (e.g. 'Dr. Gu'); "
                                    "returns just that person's slots. Omit when they have no preference."
                                ),
                            },
                        },
                        "required": ["service_type", "date_preference"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "create_booking",
                    "description": "Confirm and create a booking after the customer accepts a slot.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "lead_id": {
                                "type": "string",
                                "description": (
                                    "The lead_id returned by create_lead_result for "
                                    "this same call. Do not use the customer name, "
                                    "and do not invent or copy example IDs."
                                ),
                            },
                            "provider_id": {
                                "type": "string",
                                "description": (
                                    "The provider_id copied exactly from the accepted "
                                    "get_availability slot."
                                ),
                            },
                            "service_type": {"type": "string"},
                            "start_time": {
                                "type": "string",
                                "description": (
                                    "The ISO 8601 start_time copied exactly from the "
                                    "accepted get_availability slot, e.g. "
                                    "2026-05-14T20:00:00+00:00"
                                ),
                            },
                        },
                        "required": ["lead_id", "provider_id", "service_type", "start_time"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "reschedule_booking",
                    "description": (
                        "Move the customer's existing booking to a new time. Use when "
                        "the customer asks to change, move, or reschedule their "
                        "appointment. Do NOT call create_booking to change an "
                        "appointment — that creates a duplicate and leaves the "
                        "original on the calendar."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "lead_id": {
                                "type": "string",
                                "description": "The lead_id returned by create_lead.",
                            },
                            "new_start_time": {
                                "type": "string",
                                "description": (
                                    "The ISO 8601 start_time of the new slot, copied "
                                    "exactly from the accepted get_availability output."
                                ),
                            },
                        },
                        "required": ["lead_id", "new_start_time"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "cancel_booking",
                    "description": "Cancel the customer's existing booking when they explicitly ask to cancel.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "lead_id": {
                                "type": "string",
                                "description": "The lead_id returned by create_lead.",
                            },
                            "reason": {
                                "type": "string",
                                "description": "Optional short reason (e.g. 'customer request').",
                            },
                        },
                        "required": ["lead_id"],
                    },
                },
            },
        ]

        # Lead-capture-only tools — used when booking is off so the agent has
        # an explicit way to record reschedule/cancel intent on a lead.
        lead_capture_tools: list[dict[str, Any]] = [
            {
                "type": "function",
                "function": {
                    "name": "update_lead_change_request",
                    "description": (
                        "Use ONLY when an existing customer asks to reschedule or cancel a "
                        "previously requested appointment in lead-capture mode (no calendar "
                        "booking exists). Tag the existing lead — or create a new one as "
                        "fallback — so the business can follow up."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "request_type": {
                                "type": "string",
                                "enum": ["change", "cancellation"],
                            },
                            "note": {
                                "type": "string",
                                "description": "Brief note in the customer's own words about the request.",
                            },
                            "preferred_time": {
                                "type": "string",
                                "description": "New preferred time window (only for change requests).",
                            },
                            "customer_name": {"type": "string"},
                            "customer_phone": {"type": "string"},
                            "service_type": {"type": "string"},
                        },
                        "required": ["request_type", "note"],
                    },
                },
            },
        ]

        _tools.extend(booking_tools if booking_on else lead_capture_tools)

        # SMS booking-link tool — only when the owner enabled texting AND set a
        # URL. Most useful in lead-capture mode (no calendar), but harmless when
        # booking is on, so we gate purely on the SMS feature flag.
        if business_booking_link_url(business) is not None:
            _tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": "send_booking_link",
                        "description": (
                            "Text the customer this business's online booking link so they can "
                            "schedule themselves. Use when the caller wants to book and we don't "
                            "offer specific times. Call ONLY after the customer agrees to receive "
                            "a text and you've confirmed their mobile number."
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "customer_phone": {
                                    "type": "string",
                                    "description": (
                                        "The customer's mobile number to text. Omit to use the "
                                        "number already collected on this call."
                                    ),
                                },
                            },
                            "required": [],
                        },
                    },
                }
            )

        _tools.extend(
            [
                {
                    "type": "function",
                    "function": {
                        "name": "search_knowledge",
                        "description": (
                            "Search the knowledge base for business-specific context: service areas, "
                            "cities served, past projects, case studies, pricing details, policies, "
                            "equipment types, warranties, or FAQs. Use results as supplemental context; "
                            "structured service names, service durations, service price ranges, and "
                            "regular business hours take precedence if there is any conflict."
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "query": {"type": "string"},
                            },
                            "required": ["query"],
                        },
                    },
                },
                *([_TRANSFER_TO_TEAM_TOOL] if business_live_transfer_offered(business) else []),
                {
                    "type": "function",
                    "function": {
                        "name": "handoff_to_human",
                        # Keep in step with the handoff_to_human docstring in
                        # tools/messaging.py — chat reads that docstring, voice reads
                        # this string, and the two drifting means the phone and the
                        # widget escalate on different rules. "Upset" alone used to
                        # be enough here, so a caller saying only "I'm not happy" was
                        # escalated before the agent knew what was wrong.
                        "description": (
                            "Escalate to a human when the customer is upset about something you "
                            "already tried and failed to resolve, has a complaint about past work, "
                            "asks to speak to a person or asks for a callback / to be contacted "
                            "later, the request is out of scope, or the caller confirmed an "
                            "emergency from the Emergencies list (after reading its safety "
                            "instruction, if it has one). A request like 'can someone "
                            "call me back about this' must call this tool, even if you already "
                            "booked or handled everything else on the call — do not just answer "
                            "in words with nothing recorded. Do NOT escalate when the customer has "
                            "only said they are unhappy without saying why — "
                            "ask what is going on first. The tool's return value tells you "
                            "exactly what to say next — follow it exactly, and never promise "
                            "a follow-up yourself if no callback number ended up on file."
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "reason": {"type": "string"},
                                "trigger": {
                                    "type": "string",
                                    "enum": ["customer_requested", "agent_judgment", "emergency"],
                                    "description": (
                                        "'emergency' if the caller confirmed a situation from "
                                        "the Emergencies list in your instructions. "
                                        "'customer_requested' if the customer directly asked to "
                                        "speak to a person or asked for a callback. "
                                        "'agent_judgment' for every other case above — an "
                                        "unresolved complaint, a past-work dispute, an "
                                        "out-of-scope request, or your own uncertainty."
                                    ),
                                },
                                "customer_name": {
                                    "type": "string",
                                    "description": (
                                        "The caller's name, ONLY if not already on file for this "
                                        "call (e.g. create_lead hasn't already run). Ask once "
                                        "before escalating; never delay or skip the escalation if "
                                        "they decline."
                                    ),
                                },
                                "customer_phone": {
                                    "type": "string",
                                    "description": (
                                        "The caller's best callback number, same rule as "
                                        "customer_name — only if not already on file, and never a "
                                        "reason to delay or skip the escalation."
                                    ),
                                },
                            },
                            "required": ["reason", "trigger"],
                        },
                    },
                },
            ]
        )

        assistant: dict[str, Any] = {
            "name": f"Avansa — {business.name}",
            "model": {
                "provider": vapi_provider,
                "model": vapi_model,
                "temperature": 0.5,
                "maxTokens": 300,
                "messages": [{"role": "system", "content": system_prompt}],
                "tools": _tools if voice_agent_enabled else [],
            },
            "voice": voice,
            "firstMessage": first_message,
            "endCallMessage": "Thanks for calling. Have a great day!",
            "endCallPhrases": ["goodbye", "bye now", "thanks bye"],
            "maxDurationSeconds": 600,
            # When the agent is live, re-prompt the caller a few times before
            # giving up; only hard-end the call after ~40s of total silence.
            # The paused-state assistant keeps the old short hangup.
            "silenceTimeoutSeconds": 8 if not voice_agent_enabled else 40,
            "messagePlan": {
                "idleMessages": [
                    "Sorry, I didn't catch that — could you say it again?",
                    "Are you still there? Take your time.",
                    "I'm still here whenever you're ready.",
                ],
                "idleMessageMaxSpokenCount": 3,
                # Bumped from 10 -> 15 (2026-09-27, BACKLOG.md #22): a real call
                # showed a 9.82s customer response racing the idle prompt, which
                # fired 220ms after the customer had already answered and ate
                # their reply. 15s gives normal response latency headroom; a
                # truly silent caller just waits 5s longer before the check-in.
                "idleTimeoutSeconds": 15,
            }
            if voice_agent_enabled
            else {},
            "responseDelaySeconds": 0.4,
            "llmRequestDelaySeconds": 0.1,
            "numWordsToInterruptAssistant": 2,
            "backgroundSound": "office",
            # nova-3 with keyterms: nova-2 had no way to learn the business's
            # names and services, and misheard both on a live call (2026-10-02).
            "transcriber": {
                "provider": "deepgram",
                "model": "nova-3",
                "language": "en",
                "keyterm": transcriber_keyterms(
                    business.name,
                    await self._bookable_provider_names(business.id, db),
                    [service.name for service in services],
                ),
            },
            # Smart endpointing judges from the words whether the caller has
            # finished, instead of ending the turn on any short silence. On the
            # same call, "I'd like to have doctor..." was cut off at the pause
            # before the name. LiveKit is Vapi's recommendation for English.
            "startSpeakingPlan": {
                "smartEndpointingPlan": {"provider": "livekit"},
            },
            "serverMessages": [
                "end-of-call-report",
                "status-update",
                "hang",
                "tool-calls",
            ],
            "clientMessages": [
                "transcript",
                "hang",
                "tool-calls",
                "speech-update",
                "metadata",
            ],
            "metadata": {
                "business_id": business_id,
                "vertical": business.vertical,
                "voice_agent_enabled": voice_agent_enabled,
            },
        }

        if settings.webhook_url:
            assistant["server"] = {
                "url": f"{settings.webhook_url}/api/v1/vapi/webhook",
                "timeoutSeconds": 20,
            }
            # Webhook auth lives at the org level in Vapi:
            #   Settings → Organization → General → Authorization → Credential
            # We use a "Custom Server Credential" of type Bearer Token there.
            # Vapi attaches Authorization: Bearer <secret> to every webhook
            # request and our app/api/v1/vapi.py::_verify_vapi_signature
            # validates it against settings.vapi_webhook_secret. Single
            # source of truth — no per-assistant secret needed.

        return assistant

    async def _find_existing_vapi_assistant(
        self, business_id: str, client: httpx.AsyncClient, headers: dict
    ) -> str | None:
        """List Vapi assistants and return the id of any one stamped with our
        business_id in metadata. Self-heals an out-of-sync DB and prevents
        duplicate creation if a prior deploy raced or crashed before persisting.
        """
        try:
            resp = await client.get("https://api.vapi.ai/assistant", headers=headers)
            resp.raise_for_status()
            assistants = resp.json() or []
        except Exception as exc:
            log.warning("vapi.list_assistants_failed", error=str(exc))
            return None

        matches = [
            a for a in assistants if (a.get("metadata") or {}).get("business_id") == business_id
        ]
        if not matches:
            return None
        if len(matches) > 1:
            log.warning(
                "vapi.duplicate_assistants_detected",
                business_id=business_id,
                ids=[a.get("id") for a in matches],
            )
        return matches[0].get("id")

    async def deploy_to_vapi(self, business_id: str, db: AsyncSession) -> VapiDeployResult:
        """Render the assistant JSON and push it to the Vapi Management API.

        Stores the returned vapi_assistant_id in business.settings_json so
        subsequent deploys do a PATCH instead of POST.

        Concurrent-deploy safety:
          - Layer 1: SELECT business FOR UPDATE serializes deploys per business
            so a second caller waits and sees the first call's persisted id.
          - Layer 2: if our DB has no id, list Vapi by metadata.business_id and
            adopt any existing assistant before falling back to POST.
        """

        from sqlalchemy import select

        if not settings.vapi_api_key:
            raise ValueError("VAPI_API_KEY is not configured")

        # Layer 1: serialize concurrent deploys for the same business.
        # The lock is released when the surrounding transaction commits (in
        # get_db) so a second caller reads the just-saved vapi_assistant_id.
        biz_uuid = UUID(business_id)
        business = (
            await db.execute(select(Business).where(Business.id == biz_uuid).with_for_update())
        ).scalar_one_or_none()

        assistant_json = await self.render_vapi_assistant(business_id, db)
        existing_id: str | None = (
            business.settings_json.get("vapi_assistant_id") if business else None
        )

        headers = {
            "Authorization": f"Bearer {settings.vapi_api_key}",
            "Content-Type": "application/json",
        }

        async with httpx.AsyncClient(timeout=30) as client:
            # Layer 2: if our DB doesn't know about an assistant, check Vapi
            # before creating a new one. Adopts orphans and prevents duplicates
            # if our DB ever drifted from Vapi state.
            if not existing_id:
                adopted = await self._find_existing_vapi_assistant(business_id, client, headers)
                if adopted:
                    log.info(
                        "vapi.adopted_existing_assistant",
                        business_id=business_id,
                        assistant_id=adopted,
                    )
                    existing_id = adopted

            if existing_id:
                resp = await client.patch(
                    f"https://api.vapi.ai/assistant/{existing_id}",
                    headers=headers,
                    content=json.dumps(assistant_json),
                )
            else:
                resp = await client.post(
                    "https://api.vapi.ai/assistant",
                    headers=headers,
                    content=json.dumps(assistant_json),
                )
            resp.raise_for_status()
            data = resp.json()

        new_assistant_id = data.get("id", existing_id or "")
        deployed_at = datetime.now(UTC).isoformat()

        # Persist the assistant ID so future deploys PATCH.
        if business:
            business.settings_json = {
                **business.settings_json,
                "vapi_assistant_id": new_assistant_id,
                "vapi_deployed_at": deployed_at,
            }

        log.info(
            "vapi.deployed",
            business_id=business_id,
            assistant_id=new_assistant_id,
        )
        return VapiDeployResult(vapi_assistant_id=new_assistant_id, deployed_at=deployed_at)
