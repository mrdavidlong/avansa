"""Settings → Team & alerts: who gets alerts, and what counts as an emergency.

  GET    /api/v1/alerts/recipients                      → the alert list, in order
  POST   /api/v1/alerts/recipients                      → add a person (owner only)
  PATCH  /api/v1/alerts/recipients/{id}                 → change a person (owner only)
  DELETE /api/v1/alerts/recipients/{id}                 → remove a person (owner only)
  PUT    /api/v1/alerts/recipients/order                → reorder the list (owner only)
  POST   /api/v1/alerts/recipients/{id}/request-consent → re-send "Reply YES" (owner only)
  GET    /api/v1/alerts/emergency-rules                 → the emergency list the agent uses
  PUT    /api/v1/alerts/emergency-rules                 → set the owner's own list (owner only)
  GET    /api/v1/alerts/live-transfer                   → when the AI may ring the team live
  PUT    /api/v1/alerts/live-transfer                   → change it (owner only)
  GET    /api/v1/alerts/{business_id}/contact.vcf       → public contact card (no auth)

Tenant isolation: every query is scoped by the caller's `business_id`. The
contact card is public on purpose (Twilio fetches it to attach to the
consent text) and holds only the business's name and Avansa's own numbers.
"""

from __future__ import annotations

import re
from uuid import UUID

import structlog
from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.config import AgentConfigService
from app.agents.emergency import (
    EMERGENCY_RULES_KEY,
    UNIVERSAL_RULES,
    business_emergency_rules,
)
from app.core.auth import AuthUser, get_current_user, require_owner
from app.core.database import get_db
from app.models import (
    MAX_ALERT_RECIPIENTS,
    AlertRecipient,
    Business,
    business_live_transfer,
    business_live_transfer_person,
)
from app.schemas import (
    AlertRecipientOrder,
    AlertRecipientRead,
    AlertRecipientWrite,
    EmergencyRuleItem,
    EmergencyRulesRead,
    EmergencyRulesWrite,
    LiveTransferSetting,
)
from app.services.alert_recipients import (
    contact_card,
    list_recipients,
    own_numbers,
    request_consent,
)
from app.services.live_transfer import people_to_ring
from app.services.sms import normalize_e164

log = structlog.get_logger()
router = APIRouter()

# Deliberately loose: one @, no spaces, a dot in the domain. The real check is
# whether Resend accepts it; this only catches obvious typos.
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _invalid(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=detail)


async def _validated(
    db: AsyncSession,
    business: Business,
    body: AlertRecipientWrite,
    exclude_id: UUID | None = None,
) -> tuple[str, str | None, str | None]:
    """Check one person's details; returns (name, E.164 phone, lowercased email) or raises 422."""
    name = body.name.strip()
    if not name:
        raise _invalid("Name is required.")
    phone = None
    if body.phone and body.phone.strip():
        phone = normalize_e164(body.phone)
        if phone is None:
            raise _invalid(f"{body.phone!r} isn't a valid phone number.")
    email = body.email.strip().lower() if body.email and body.email.strip() else None
    if email and not _EMAIL_RE.match(email):
        raise _invalid(f"{body.email!r} isn't a valid email address.")
    if body.sms_enabled and phone is None:
        raise _invalid("Text alerts need a phone number.")
    if body.email_enabled and email is None:
        raise _invalid("Email alerts need an email address.")
    if not (body.sms_enabled or body.email_enabled or body.takes_live_calls):
        raise _invalid("Choose at least one way to reach this person.")
    if body.takes_live_calls:
        if phone is None:
            raise _invalid("Taking live emergency calls needs a phone number.")
        if phone in own_numbers(business):
            raise _invalid(
                "Live calls must go to a personal cell, not the business line or an Avansa "
                "number: a transfer there can loop back to the AI."
            )
    if phone is not None:
        same_phone = select(AlertRecipient.id).where(
            AlertRecipient.business_id == business.id, AlertRecipient.phone == phone
        )
        if exclude_id is not None:
            same_phone = same_phone.where(AlertRecipient.id != exclude_id)
        duplicate = await db.scalar(same_phone)
        if duplicate is not None:
            raise _invalid("Someone on the list already has that phone number.")
    return name, phone, email


async def _business(db: AsyncSession, user: AuthUser) -> Business:
    business = await db.get(Business, user.business_id)
    if business is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Business not found")
    return business


async def _recipient(db: AsyncSession, user: AuthUser, recipient_id: UUID) -> AlertRecipient:
    """The caller's business's recipient, or 404 (also for another business's id)."""
    recipient = await db.get(AlertRecipient, recipient_id)
    if recipient is None or recipient.business_id != user.business_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    return recipient


@router.get("/recipients", response_model=list[AlertRecipientRead])
async def get_recipients(
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[AlertRecipient]:
    """The business's alert list, in order. Any signed-in user can read it."""
    return await list_recipients(db, user.business_id)


@router.post("/recipients", response_model=AlertRecipientRead, status_code=status.HTTP_201_CREATED)
async def add_recipient(
    body: AlertRecipientWrite,
    user: AuthUser = Depends(require_owner),
    db: AsyncSession = Depends(get_db),
) -> AlertRecipient:
    """Add a person at the end of the list and text them the "Reply YES" request.

    Errors: 422 for invalid details, a duplicate phone, a live-call number that
    is the business's own line, or a full list (MAX_ALERT_RECIPIENTS).
    """
    business = await _business(db, user)
    count = await db.scalar(
        select(func.count())
        .select_from(AlertRecipient)
        .where(AlertRecipient.business_id == business.id)
    )
    if (count or 0) >= MAX_ALERT_RECIPIENTS:
        raise _invalid(f"The alert list holds at most {MAX_ALERT_RECIPIENTS} people.")
    name, phone, email = await _validated(db, business, body)
    last = await db.scalar(
        select(func.max(AlertRecipient.position)).where(AlertRecipient.business_id == business.id)
    )
    recipient = AlertRecipient(
        business_id=business.id,
        position=(last + 1) if last is not None else 0,
        name=name,
        phone=phone,
        email=email,
        sms_enabled=body.sms_enabled,
        email_enabled=body.email_enabled,
        takes_live_calls=body.takes_live_calls,
        sms_consent="pending",
    )
    db.add(recipient)
    await db.flush()
    await request_consent(db, business, recipient)
    await db.flush()
    await db.refresh(recipient)
    return recipient


@router.patch("/recipients/{recipient_id}", response_model=AlertRecipientRead)
async def update_recipient(
    recipient_id: UUID,
    body: AlertRecipientWrite,
    user: AuthUser = Depends(require_owner),
    db: AsyncSession = Depends(get_db),
) -> AlertRecipient:
    """Replace a person's details. A new phone number needs a new YES, so it resets consent and asks again."""
    business = await _business(db, user)
    recipient = await _recipient(db, user, recipient_id)
    name, phone, email = await _validated(db, business, body, exclude_id=recipient.id)
    phone_changed = phone != recipient.phone
    recipient.name, recipient.phone, recipient.email = name, phone, email
    recipient.sms_enabled = body.sms_enabled
    recipient.email_enabled = body.email_enabled
    recipient.takes_live_calls = body.takes_live_calls
    if phone_changed:
        recipient.sms_consent, recipient.sms_consent_at = "pending", None
        recipient.consent_requested_at = None
    await db.flush()
    if phone_changed or (recipient.sms_enabled and recipient.consent_requested_at is None):
        await request_consent(db, business, recipient)
        await db.flush()
    await db.refresh(recipient)
    return recipient


@router.delete("/recipients/{recipient_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_recipient(
    recipient_id: UUID,
    user: AuthUser = Depends(require_owner),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Remove a person from the list."""
    recipient = await _recipient(db, user, recipient_id)
    await db.delete(recipient)
    await db.flush()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put("/recipients/order", response_model=list[AlertRecipientRead])
async def reorder_recipients(
    body: AlertRecipientOrder,
    user: AuthUser = Depends(require_owner),
    db: AsyncSession = Depends(get_db),
) -> list[AlertRecipient]:
    """Set the list's order. 422 unless `ids` is exactly this business's list, each id once."""
    recipients = await list_recipients(db, user.business_id)
    by_id = {r.id: r for r in recipients}
    if len(body.ids) != len(set(body.ids)) or set(body.ids) != set(by_id):
        raise _invalid("Send every person on the list exactly once.")
    for position, recipient_id in enumerate(body.ids):
        by_id[recipient_id].position = position
    await db.flush()
    return await list_recipients(db, user.business_id)


@router.post("/recipients/{recipient_id}/request-consent", response_model=AlertRecipientRead)
async def resend_consent_request(
    recipient_id: UUID,
    user: AuthUser = Depends(require_owner),
    db: AsyncSession = Depends(get_db),
) -> AlertRecipient:
    """Text the "Reply YES" request again. 422 when they already said yes or have no phone."""
    business = await _business(db, user)
    recipient = await _recipient(db, user, recipient_id)
    if recipient.sms_consent == "granted":
        raise _invalid("They already replied YES.")
    if not recipient.phone or not recipient.sms_enabled:
        raise _invalid("Text alerts aren't on for this person.")
    await request_consent(db, business, recipient)
    await db.flush()
    await db.refresh(recipient)
    return recipient


def _rules_read(business: Business) -> EmergencyRulesRead:
    universal_count = len(UNIVERSAL_RULES)
    rules = business_emergency_rules(business)[universal_count:]
    return EmergencyRulesRead(
        universal=[EmergencyRuleItem(symptom=r.symptom, safety=r.safety) for r in UNIVERSAL_RULES],
        rules=[EmergencyRuleItem(symptom=r.symptom, safety=r.safety) for r in rules],
        is_default=EMERGENCY_RULES_KEY not in (business.settings_json or {}),
    )


@router.get("/emergency-rules", response_model=EmergencyRulesRead)
async def get_emergency_rules(
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> EmergencyRulesRead:
    """What the agent treats as an emergency here: universal rules, then the business's (or its defaults)."""
    return _rules_read(await _business(db, user))


@router.put("/emergency-rules", response_model=EmergencyRulesRead)
async def set_emergency_rules(
    body: EmergencyRulesWrite,
    user: AuthUser = Depends(require_owner),
    db: AsyncSession = Depends(get_db),
) -> EmergencyRulesRead:
    """Save the owner's own emergency list (null restores the vertical defaults).

    The list is part of the agent's prompt, so the phone assistant is
    redeployed right away. A failed redeploy is logged, not raised: web chat
    already uses the new list, and the next deploy carries it to the phone.
    """
    business = await _business(db, user)
    settings_json = dict(business.settings_json or {})
    if body.rules is None:
        settings_json.pop(EMERGENCY_RULES_KEY, None)
    else:
        settings_json[EMERGENCY_RULES_KEY] = [
            {"symptom": r.symptom.strip(), "safety": (r.safety or "").strip() or None}
            for r in body.rules
            if r.symptom.strip()
        ]
    business.settings_json = settings_json
    await db.flush()
    await _redeploy_voice(db, business, "emergency_rules")
    return _rules_read(business)


async def _redeploy_voice(db: AsyncSession, business: Business, why: str) -> None:
    """Push the changed prompt/tools to the phone assistant; a failure is logged, not raised.

    Web chat renders the prompt per message, so it's already current; only
    the phone assistant keeps a copy on Vapi's side.
    """
    if not (business.settings_json or {}).get("vapi_assistant_id"):
        return
    try:
        await AgentConfigService().deploy_to_vapi(str(business.id), db)
    except Exception as exc:
        log.error(
            "alerts.vapi_redeploy_failed", business_id=str(business.id), why=why, error=str(exc)
        )


@router.get("/live-transfer", response_model=LiveTransferSetting)
async def get_live_transfer(
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> LiveTransferSetting:
    """When the AI may put a caller through to the team, and how many people it would ring."""
    business = await _business(db, user)
    return LiveTransferSetting(
        mode=business_live_transfer(business),
        person_mode=business_live_transfer_person(business),
        people=len(await people_to_ring(db, business)),
    )


@router.put("/live-transfer", response_model=LiveTransferSetting)
async def set_live_transfer(
    body: LiveTransferSetting,
    user: AuthUser = Depends(require_owner),
    db: AsyncSession = Depends(get_db),
) -> LiveTransferSetting:
    """Set when live transfer rings the team: for emergencies (off, after hours, always) and for "wants a person" (off, after hours).

    Redeploys the phone assistant (its tools and prompt change). A
    `person_mode` left out keeps its current value.

    Errors: 422 when turning either on with nobody on the list who takes live calls.
    """
    business = await _business(db, user)
    person_mode = body.person_mode or business_live_transfer_person(business)
    people = len(await people_to_ring(db, business))
    if (body.mode != "off" or person_mode != "off") and people == 0:
        raise _invalid(
            'Nobody on the alert list takes live calls yet. Tick "Takes live emergency calls" '
            "for at least one person with a personal cell."
        )
    business.settings_json = {
        **(business.settings_json or {}),
        "live_transfer": body.mode,
        "live_transfer_person": person_mode,
    }
    await db.flush()
    await _redeploy_voice(db, business, "live_transfer")
    return LiveTransferSetting(mode=body.mode, person_mode=person_mode, people=people)


@router.get("/{business_id}/contact.vcf")
async def get_contact_card(business_id: UUID, db: AsyncSession = Depends(get_db)) -> Response:
    """The business's alert contact card (vCard). Public: Twilio fetches it for the consent text."""
    business = await db.get(Business, business_id)
    if business is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    return Response(
        content=contact_card(business),
        media_type="text/vcard",
        headers={"Content-Disposition": 'attachment; filename="avansa-alerts.vcf"'},
    )
