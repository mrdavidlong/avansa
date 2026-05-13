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

import structlog
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import run_vapi_tool_call
from app.agents.config import AgentConfigService
from app.core.config import settings
from app.core.database import get_db
from app.models import Business, Conversation, Message

log = structlog.get_logger()
router = APIRouter()

_config_svc = AgentConfigService()


def _verify_vapi_signature(body: bytes, signature_header: str | None) -> bool:
    """Return True if the HMAC signature is valid (or we're in dev mode)."""
    if settings.env == "dev":
        return True
    if not signature_header or not settings.vapi_webhook_secret:
        return False
    expected = hmac.new(
        settings.vapi_webhook_secret.encode(),
        body,
        hashlib.sha256,
    ).hexdigest()
    # Vapi sends "sha256=<hex>" format.
    provided = signature_header.removeprefix("sha256=")
    return hmac.compare_digest(expected, provided)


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


@router.post("/webhook", status_code=status.HTTP_200_OK)
async def vapi_webhook(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Receive all Vapi server messages and route by type."""
    body = await request.body()
    signature = request.headers.get("X-Vapi-Signature")

    if not _verify_vapi_signature(body, signature):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid signature")

    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON")

    message = payload.get("message", {})
    msg_type = message.get("type", "")

    log.info("vapi.webhook", message_type=msg_type)

    # ── assistant-request ─────────────────────────────────────────────────────
    # Vapi asks us which assistant to use for this call. We return the assistant
    # JSON rendered from the business's agent config. This is called at the very
    # start of each inbound call when no static assistant ID is configured.
    if msg_type == "assistant-request":
        call = message.get("call", {})
        # business_id may be passed in call.metadata by the Vapi phone number config.
        meta = call.get("metadata", {})
        business_id_str = meta.get("business_id")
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
        call = message.get("call", {})
        call_id = call.get("id", "")
        meta = call.get("metadata", {})
        business_id_str = meta.get("business_id", "")

        # Resolve or create a conversation for this call.
        if business_id_str:
            try:
                business_uuid = uuid.UUID(business_id_str)
                conv = await _get_or_create_conversation(business_uuid, call_id, db)
                conversation_id = str(conv.id)
            except Exception:
                conversation_id = call_id
        else:
            conversation_id = call_id

        results = []
        for tool_call in message.get("toolCallList", []):
            tool_call_id = tool_call.get("id", "")
            fn = tool_call.get("function", {})
            tool_name = fn.get("name", "")
            try:
                raw_args = fn.get("arguments", "{}")
                tool_inputs = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            except json.JSONDecodeError:
                tool_inputs = {}

            result_str = await run_vapi_tool_call(
                business_id=business_id_str,
                conversation_id=conversation_id,
                tool_name=tool_name,
                tool_inputs=tool_inputs,
                db=db,
            )
            results.append({"toolCallId": tool_call_id, "result": result_str})

        return {"results": results}

    # ── end-of-call-report ────────────────────────────────────────────────────
    # Vapi sends the full call transcript after the call ends.
    if msg_type == "end-of-call-report":
        call = message.get("call", {})
        call_id = call.get("id", "")
        meta = call.get("metadata", {})
        business_id_str = meta.get("business_id", "")

        if not business_id_str:
            log.warning("vapi.end_of_call.no_business_id", call_id=call_id)
            return {"status": "ok"}

        try:
            business_uuid = uuid.UUID(business_id_str)
        except ValueError:
            return {"status": "ok"}

        conv = await _get_or_create_conversation(business_uuid, call_id, db)
        conv.status = "closed"

        # Persist transcript messages from the artifact.
        artifact = message.get("artifact", {})
        transcript_messages = artifact.get("messages", [])

        for tm in transcript_messages:
            role = tm.get("role", "")
            content = tm.get("content", "") or tm.get("message", "")
            if not content:
                continue
            sender_type = "customer" if role == "user" else "ai"
            direction = "in" if role == "user" else "out"
            db.add(
                Message(
                    conversation_id=conv.id,
                    direction=direction,
                    sender_type=sender_type,
                    body=content,
                )
            )

        await db.flush()
        log.info(
            "vapi.end_of_call_persisted",
            call_id=call_id,
            messages_count=len(transcript_messages),
        )
        return {"status": "ok"}

    # ── status-update ─────────────────────────────────────────────────────────
    if msg_type == "status-update":
        call_status = message.get("status", "")
        call = message.get("call", {})
        call_id = call.get("id", "")
        meta = call.get("metadata", {})
        business_id_str = meta.get("business_id", "")

        if business_id_str and call_id:
            try:
                result = await db.execute(
                    select(Conversation).where(
                        Conversation.external_thread_id == call_id
                    )
                )
                conv = result.scalar_one_or_none()
                if conv and call_status in ("ended", "busy", "no-answer", "failed"):
                    conv.status = "closed"
            except Exception as exc:
                log.warning("vapi.status_update.error", error=str(exc))

        return {"status": "ok"}

    # ── hang / speech-update / other ─────────────────────────────────────────
    return {"status": "ok"}
