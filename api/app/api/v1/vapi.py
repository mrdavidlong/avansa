"""Vapi webhook handler.

Vapi sends all server-side events to this endpoint. We route by message type:

  assistant-request   → Return rendered assistant JSON (no DB write needed).
  status-update       → Update conversation.status in DB.
  tool-calls          → Dispatch to agent tool functions; return results.
  end-of-call-report  → Persist transcript as Message rows; trigger follow-ups.
  hang / speech-update → Acknowledge with 200, no action required.

HMAC validation: Vapi signs each request with X-Vapi-Signature using
VAPI_WEBHOOK_SECRET. Validation is skipped in dev mode (ENV=dev).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import UTC, datetime
from typing import Any

import structlog
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import run_vapi_tool_call
from app.agents.config import AgentConfigService
from app.agents.caller_type import ensure_conversation_caller_type
from app.agents.sentiment import ensure_conversation_sentiment
from app.agents.summarize import ensure_lead_summary
from app.agents.tools.lead_tools import link_conversation_to_caller
from app.core.config import settings
from app.core.database import get_db
from app.models import Agent, Booking, Business, Conversation, Lead, Message

log = structlog.get_logger()
router = APIRouter()

_config_svc = AgentConfigService()


def _metadata_from_call(call: dict) -> dict:
    """Return Vapi call metadata regardless of which object carries it."""
    meta = call.get("metadata")
    if isinstance(meta, dict):
        return meta

    assistant = call.get("assistant", {})
    if isinstance(assistant, dict) and isinstance(assistant.get("metadata"), dict):
        return assistant["metadata"]

    return {}


def _assistant_id_from_message(message: dict) -> str:
    """Extract assistant id from common Vapi webhook payload shapes."""
    call = message.get("call", {})
    candidates = [
        call.get("assistantId"),
        call.get("assistant_id"),
        message.get("assistantId"),
        message.get("assistant_id"),
    ]

    assistant = call.get("assistant", {})
    if isinstance(assistant, dict):
        candidates.extend([assistant.get("id"), assistant.get("assistantId")])

    message_assistant = message.get("assistant", {})
    if isinstance(message_assistant, dict):
        candidates.extend([message_assistant.get("id"), message_assistant.get("assistantId")])

    return next((str(candidate) for candidate in candidates if candidate), "")


async def _business_id_for_vapi_message(message: dict, db: AsyncSession) -> str:
    """Resolve business_id from metadata, falling back to stored Vapi assistant id."""
    call = message.get("call", {})
    meta = _metadata_from_call(call)
    business_id = meta.get("business_id")
    if business_id:
        return str(business_id)

    assistant_id = _assistant_id_from_message(message)
    if not assistant_id:
        return ""

    result = await db.execute(select(Business))
    for business in result.scalars().all():
        if (business.settings_json or {}).get("vapi_assistant_id") == assistant_id:
            log.info(
                "vapi.business_id_resolved_by_assistant",
                assistant_id=assistant_id,
                business_id=str(business.id),
            )
            return str(business.id)

    return ""


async def _voice_agent_enabled(business_id: str, db: AsyncSession) -> bool:
    """Return whether the business's voice agent should handle calls."""
    try:
        business_uuid = uuid.UUID(business_id)
    except ValueError:
        return False

    result = await db.execute(
        select(Agent)
        .where(
            Agent.business_id == business_uuid,
            Agent.type == "concierge",
        )
        .order_by(Agent.updated_at.desc(), Agent.created_at.desc())
    )
    agent = result.scalars().first()
    return agent.voice_agent_enabled if agent else True


def _verify_vapi_signature(
    body: bytes,
    signature_header: str | None,
    secret_header: str | None,
) -> bool:
    """Return True if the request is authenticated (or we're in dev mode).

    Vapi's current dashboard exposes auth via **Settings → Organization →
    General → Authorization → HTTP Headers**, which lets you attach a static
    header (e.g. `X-Vapi-Secret: <value>`) to every outbound webhook. We
    compare that header value against ``settings.vapi_webhook_secret`` using
    a constant-time compare.

    HMAC signing (``X-Vapi-Signature: sha256=<hex>``) is the older path —
    Vapi still emits it if you set ``server.secret`` on the assistant JSON,
    and we keep the validation branch so previously-deployed assistants
    don't suddenly break after a redeploy.

    Either path succeeds ⇒ request is trusted. Dev mode short-circuits.
    """
    if settings.env == "dev":
        return True
    if not settings.vapi_webhook_secret:
        # No secret configured ⇒ nothing to validate against; reject.
        return False

    expected_secret = settings.vapi_webhook_secret.encode()

    # Path A — shared-secret header match (matches the current Vapi UI).
    if secret_header and hmac.compare_digest(expected_secret, secret_header.encode()):
        return True

    # Path B — HMAC-SHA256 signature (legacy, still supported via
    # assistant.server.secret in the API). Format: "sha256=<hex>".
    if signature_header:
        expected_sig = hmac.new(expected_secret, body, hashlib.sha256).hexdigest()
        provided = signature_header.removeprefix("sha256=")
        if hmac.compare_digest(expected_sig, provided):
            return True

    return False


async def _get_or_create_conversation(
    business_id: uuid.UUID,
    call_id: str,
    db: AsyncSession,
) -> Conversation:
    """Find an existing conversation by Vapi call ID or create a new one."""
    result = await db.execute(
        select(Conversation).where(
            Conversation.business_id == business_id,
            Conversation.external_thread_id == call_id,
        )
    )
    conv = result.scalar_one_or_none()
    if conv is None:
        conv = Conversation(
            business_id=business_id,
            channel="phone",
            status="open",
            external_thread_id=call_id,
        )
        db.add(conv)
        await db.flush()
        await db.refresh(conv)
    return conv


def _transcript_line_time(line: dict[str, Any]) -> datetime | None:
    """When a line of a Vapi call transcript was spoken, or None if unknown.

    `line` is one entry of the end-of-call report's `artifact.messages`;
    Vapi's `time` field is milliseconds since the Unix epoch. Anything that
    isn't a positive number (missing, a string) returns None.
    """
    raw = line.get("time")
    if isinstance(raw, bool) or not isinstance(raw, int | float) or raw <= 0:
        return None
    return datetime.fromtimestamp(raw / 1000, UTC)


@router.post("/webhook", status_code=status.HTTP_200_OK)
async def vapi_webhook(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Receive all Vapi server messages and route by type."""
    body = await request.body()
    signature = request.headers.get("X-Vapi-Signature")
    # Vapi's HTTP-Headers feature attaches whatever custom headers you
    # configure org-wide; we accept either X-Vapi-Secret or Authorization
    # ("Bearer <secret>") so the operator can pick whichever naming feels
    # natural in the Vapi dashboard.
    secret_header = request.headers.get("X-Vapi-Secret")
    if not secret_header:
        auth = request.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            secret_header = auth[7:].strip()

    if not _verify_vapi_signature(body, signature, secret_header):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid signature")

    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON")

    message = payload.get("message", {})
    msg_type = message.get("type", "")
    call = message.get("call", {})
    call_id = call.get("id", "")
    call_meta = _metadata_from_call(call)
    assistant_id = _assistant_id_from_message(message)

    log.info(
        "vapi.webhook",
        message_type=msg_type,
        call_id=call_id,
        assistant_id=assistant_id,
        metadata_keys=sorted(call_meta.keys()),
        has_business_id=bool(call_meta.get("business_id")),
    )

    # ── assistant-request ─────────────────────────────────────────────────────
    # Vapi asks us which assistant to use for this call. We return the assistant
    # JSON rendered from the business's agent config. This is called at the very
    # start of each inbound call when no static assistant ID is configured.
    if msg_type == "assistant-request":
        # business_id may be passed in call.metadata by the Vapi phone number config.
        meta = _metadata_from_call(call)
        business_id_str = meta.get("business_id")
        log.info(
            "vapi.assistant_request",
            call_id=call_id,
            assistant_id=assistant_id,
            metadata=meta,
            business_id=business_id_str,
        )
        if not business_id_str:
            raise HTTPException(status_code=400, detail="business_id missing from call metadata")

        business_uuid = uuid.UUID(business_id_str)
        business = await db.get(Business, business_uuid)
        if business is None:
            raise HTTPException(status_code=404, detail="Business not found")

        assistant_json = await _config_svc.render_vapi_assistant(business_id_str, db)
        return {"assistant": assistant_json}

    # ── tool-calls ────────────────────────────────────────────────────────────
    # The Vapi assistant needs to invoke one or more tools during a live call.
    if msg_type == "tool-calls":
        business_id_str = await _business_id_for_vapi_message(message, db)
        tool_calls = message.get("toolCallList", [])

        log.info(
            "vapi.tool_calls.received",
            call_id=call_id,
            assistant_id=assistant_id,
            business_id=business_id_str,
            tool_count=len(tool_calls),
            tool_names=[tc.get("function", {}).get("name", "") for tc in tool_calls],
        )

        if business_id_str:
            try:
                uuid.UUID(business_id_str)
            except ValueError:
                log.warning(
                    "vapi.tool_calls.invalid_business_id",
                    call_id=call_id,
                    assistant_id=assistant_id,
                    business_id=business_id_str,
                )
                business_id_str = ""

        if business_id_str and not await _voice_agent_enabled(business_id_str, db):
            log.info(
                "vapi.tool_calls.skipped_agent_disabled",
                call_id=call_id,
                assistant_id=assistant_id,
                business_id=business_id_str,
                tool_count=len(tool_calls),
            )
            return {
                "results": [
                    {
                        "toolCallId": tool_call.get("id", ""),
                        "result": (
                            "The AI receptionist is currently paused for this business. "
                            "Do not run tools or schedule appointments."
                        ),
                    }
                    for tool_call in tool_calls
                ]
            }

        # Resolve or create a conversation for this call.
        if business_id_str:
            try:
                business_uuid = uuid.UUID(business_id_str)
                conv = await _get_or_create_conversation(business_uuid, call_id, db)
                conversation_id = str(conv.id)
                log.info(
                    "vapi.tool_calls.conversation_resolved",
                    call_id=call_id,
                    business_id=business_id_str,
                    conversation_id=conversation_id,
                )
            except Exception as exc:
                log.warning(
                    "vapi.tool_calls.conversation_fallback",
                    call_id=call_id,
                    business_id=business_id_str,
                    error=str(exc),
                )
                conversation_id = call_id
        else:
            log.warning(
                "vapi.tool_calls.no_business_id",
                call_id=call_id,
                assistant_id=assistant_id,
                metadata=call_meta,
            )
            conversation_id = call_id

        results = []
        for tool_call in tool_calls:
            tool_call_id = tool_call.get("id", "")
            fn = tool_call.get("function", {})
            tool_name = fn.get("name", "")
            try:
                raw_args = fn.get("arguments", "{}")
                tool_inputs = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            except json.JSONDecodeError as exc:
                log.warning(
                    "vapi.tool_call.bad_arguments",
                    call_id=call_id,
                    tool_call_id=tool_call_id,
                    tool_name=tool_name,
                    error=str(exc),
                )
                tool_inputs = {}

            log.info(
                "vapi.tool_call.dispatch",
                call_id=call_id,
                tool_call_id=tool_call_id,
                tool_name=tool_name,
                business_id=business_id_str,
                conversation_id=conversation_id,
                input_keys=sorted(tool_inputs.keys()) if isinstance(tool_inputs, dict) else [],
            )

            if not business_id_str:
                result_str = (
                    "Unable to run tool: missing business_id in Vapi call metadata. "
                    "Please check assistant or phone-number metadata configuration."
                )
                log.warning(
                    "vapi.tool_call.skipped_no_business_id",
                    call_id=call_id,
                    tool_call_id=tool_call_id,
                    tool_name=tool_name,
                    assistant_id=assistant_id,
                )
                results.append({"toolCallId": tool_call_id, "result": result_str})
                continue

            result_str = await run_vapi_tool_call(
                business_id=business_id_str,
                conversation_id=conversation_id,
                tool_name=tool_name,
                tool_inputs=tool_inputs,
                db=db,
                # Caller ID from the call itself, so "this number" resolves to
                # the line they're calling from (app.agents.tools.phone).
                caller_number=(call.get("customer") or {}).get("number"),
                # Vapi's live-control URL for this call, so transfer_to_team
                # can have Vapi hand the caller to our bridge number.
                control_url=(call.get("monitor") or {}).get("controlUrl"),
            )
            log.info(
                "vapi.tool_call.result",
                call_id=call_id,
                tool_call_id=tool_call_id,
                tool_name=tool_name,
                result_preview=result_str[:1500],
            )
            results.append({"toolCallId": tool_call_id, "result": result_str})

        return {"results": results}

    # ── end-of-call-report ────────────────────────────────────────────────────
    # Vapi sends the full call transcript after the call ends.
    if msg_type == "end-of-call-report":
        business_id_str = await _business_id_for_vapi_message(message, db)

        if not business_id_str:
            log.warning(
                "vapi.end_of_call.no_business_id",
                call_id=call_id,
                assistant_id=assistant_id,
                metadata=call_meta,
            )
            return {"status": "ok"}

        try:
            business_uuid = uuid.UUID(business_id_str)
        except ValueError:
            log.warning(
                "vapi.end_of_call.invalid_business_id",
                call_id=call_id,
                business_id=business_id_str,
            )
            return {"status": "ok"}

        conv = await _get_or_create_conversation(business_uuid, call_id, db)
        conv.status = "closed"
        # Every call from a real number gets a contact, so a caller who only
        # asked a question still shows on the Contacts page. Best-effort: a
        # failure here must not lose the transcript below.
        try:
            await link_conversation_to_caller(db, conv, (call.get("customer") or {}).get("number"))
        except Exception as exc:
            log.warning(
                "vapi.end_of_call.contact_link_error",
                call_id=call_id,
                conversation_id=str(conv.id),
                error=str(exc),
            )

        # Persist transcript messages from the artifact.
        artifact = message.get("artifact", {})
        transcript_messages = artifact.get("messages", [])

        persisted_messages_count = 0
        for tm in transcript_messages:
            role = tm.get("role", "")
            content = tm.get("content", "") or tm.get("message", "")
            if not content:
                continue
            if role == "system":
                conv.system_prompt = content
                continue
            sender_type = "customer" if role == "user" else "ai"
            direction = "in" if role == "user" else "out"
            message_row = Message(
                conversation_id=conv.id,
                direction=direction,
                sender_type=sender_type,
                body=content,
            )
            # The whole transcript is saved at once after the call, so use
            # when each line was actually spoken; lines without a time fall
            # back to the model default, which still keeps them in order.
            spoken_at = _transcript_line_time(tm)
            if spoken_at is not None:
                message_row.created_at = spoken_at
            db.add(message_row)
            persisted_messages_count += 1

        await db.flush()
        log.info(
            "vapi.end_of_call_persisted",
            call_id=call_id,
            business_id=business_id_str,
            conversation_id=str(conv.id),
            transcript_messages_count=len(transcript_messages),
            persisted_messages_count=persisted_messages_count,
        )

        # `conv.status = "closed"` above plus this flush leaves `updated_at`
        # expired: it has a server-side `onupdate=func.now()`, so SQLAlchemy
        # can't know the new value without a refetch. ensure_conversation_sentiment
        # reads conv.updated_at synchronously (to pin it after writing sentiment);
        # an expired attribute accessed outside an explicit await raises
        # MissingGreenlet under asyncio rather than lazy-loading. Targeted
        # refresh only — never a bare db.refresh(conv), which would also touch
        # `customer` (lazy="raise") and trade this crash for that one
        # (tasks/lessons.md L19).
        await db.refresh(conv, attribute_names=["updated_at"])

        # Score sentiment now rather than waiting for someone to open the
        # conversation. Deliberately OUTSIDE the `if conv.lead_id:` block below:
        # summaries are per-lead, but sentiment is per-conversation, and an
        # out-of-scope call that never created a lead still has a customer who
        # felt something — exactly the kind of call an owner wants flagged.
        # force=True for the same reason as the summary: the end-of-call
        # transcript is the canonical record. Only the LLM call inside
        # score_conversation_sentiment is self-guarded; a DB-level failure
        # elsewhere in the scoring path would propagate, so this call site
        # wraps it explicitly — same pattern as GET /conversations/{id}
        # (api/v1/conversations.py) and the summary block just below.
        try:
            await ensure_conversation_sentiment(db, conv, force=True)
        except Exception as exc:
            log.warning(
                "vapi.end_of_call.sentiment_error",
                call_id=call_id,
                conversation_id=str(conv.id),
                error=str(exc),
            )

        # What kind of caller this was (prospect, spam, vendor, ...), so the
        # Contacts page can hide robocalls and pitches. Never raises.
        await ensure_conversation_caller_type(db, conv)

        # Generate the conversation summary on call end. force=True because
        # the end-of-call transcript is the canonical record of the call —
        # any earlier summary (from the agent's update_lead_intake or an
        # in-call create_booking) was based on partial info and may miss
        # post-booking turns ("oh, the gate code is 1234").
        if conv.lead_id:
            lead = await db.get(Lead, conv.lead_id)
            if lead is not None:
                try:
                    await ensure_lead_summary(db, lead, force=True)
                except Exception as exc:
                    log.warning(
                        "vapi.end_of_call.summary_error",
                        call_id=call_id,
                        lead_id=str(conv.lead_id),
                        error=str(exc),
                    )

                # Voice-call transcripts don't reach the DB until this handler,
                # so any in-call create_booking synced a GCal event without a
                # summary. Re-patch the event description now that the summary
                # exists on the lead.
                try:
                    booking_rows = await db.execute(
                        select(Booking).where(
                            Booking.lead_id == conv.lead_id,
                            Booking.status == "scheduled",
                            Booking.external_system == "google_calendar",
                            Booking.external_booking_id.is_not(None),
                        )
                    )
                    bookings_to_resync = list(booking_rows.scalars().all())
                    if bookings_to_resync:
                        from app.adapters.booking.factory import get_booking_adapter

                        adapter = await get_booking_adapter(db, business_uuid)
                        sync = getattr(adapter, "sync_event_metadata", None)
                        if sync is not None:
                            for bk in bookings_to_resync:
                                await sync(bk.id)
                except Exception as exc:
                    log.warning(
                        "vapi.end_of_call.gcal_resync_error",
                        call_id=call_id,
                        lead_id=str(conv.lead_id),
                        error=str(exc),
                    )

        return {"status": "ok"}

    # ── status-update ─────────────────────────────────────────────────────────
    if msg_type == "status-update":
        call_status = message.get("status", "")
        business_id_str = await _business_id_for_vapi_message(message, db)

        log.info(
            "vapi.status_update",
            call_id=call_id,
            assistant_id=assistant_id,
            business_id=business_id_str,
            status=call_status,
        )

        if business_id_str and call_id:
            try:
                result = await db.execute(
                    select(Conversation).where(Conversation.external_thread_id == call_id)
                )
                conv = result.scalar_one_or_none()
                if conv and call_status in ("ended", "busy", "no-answer", "failed"):
                    conv.status = "closed"
            except Exception as exc:
                log.warning("vapi.status_update.error", error=str(exc))

        return {"status": "ok"}

    # ── hang / speech-update / other ─────────────────────────────────────────
    return {"status": "ok"}
