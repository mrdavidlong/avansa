"""All ORM entity models.

Tables match ARCHITECTURE_v3.md §3. Tenant isolation: every business-scoped
table has a `business_id` FK with an index.

We keep all entities in one module for now because:
- Solo dev — fewer files = faster to navigate
- Alembic autogenerate sees everything via a single import
- Splitting is cheap to do later when files get noisy
"""

import re
from datetime import UTC, datetime, time, timedelta
from typing import Any, Literal
from uuid import UUID

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    Time,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPKMixin

DEFAULT_BUSINESS_HOURS: dict[str, dict[str, str]] = {
    "monday": {"open": "09:00", "close": "17:00"},
    "tuesday": {"open": "09:00", "close": "17:00"},
    "wednesday": {"open": "09:00", "close": "17:00"},
    "thursday": {"open": "09:00", "close": "17:00"},
    "friday": {"open": "09:00", "close": "17:00"},
}


# How the AI handles scheduling, as a single per-business mode. One source of
# truth, stored at settings_json.booking_mode. Replaces the old pair of
# booking_enabled / sms_booking_link_enabled booleans (backfilled to an explicit
# mode by the alembic data migration, so the reader below needs no derivation).
#   none           — pure message-taker; AI never asks for a time or books.
#   preferred_time — AI asks for a preferred window, captures it on the lead.
#   booking_link       — AI offers to text the owner's booking link (booking_link_url).
#   calendar       — AI offers real slots and books them (native or +Google).
BOOKING_MODES: tuple[str, ...] = ("none", "preferred_time", "booking_link", "calendar")
DEFAULT_BOOKING_MODE = "none"


def default_business_settings() -> dict[str, Any]:
    # New businesses default to "no booking" so the AI never books — or even
    # promises scheduling — without explicit owner opt-in. Owners pick a richer
    # mode from the Appointment Booking tab once they're ready; that's the
    # upsell moment.
    return {
        "hours": {day: hours.copy() for day, hours in DEFAULT_BUSINESS_HOURS.items()},
        "booking_mode": DEFAULT_BOOKING_MODE,
    }


def business_booking_mode(business: "Business | None") -> str:
    """Single source of truth for how the AI handles scheduling.

    Returns one of BOOKING_MODES. Every business row carries an explicit
    booking_mode after the backfill migration, so this is a plain read with a
    conservative fallback: an absent/unknown value (a null business, or a row
    that somehow predates the field) means "none" — an unidentifiable business
    must not book.
    """
    if business is None:
        return DEFAULT_BOOKING_MODE
    mode = (business.settings_json or {}).get("booking_mode")
    return mode if mode in BOOKING_MODES else DEFAULT_BOOKING_MODE


def business_booking_enabled(business: "Business | None") -> bool:
    """True only in calendar mode — i.e. the AI may offer slots and book.

    Semantic accessor over business_booking_mode(); the booking tools and the
    Vapi booking-tool guard gate on this.
    """
    return business_booking_mode(business) == "calendar"


def normalize_skill_tag(skill: str) -> str:
    """Canonical form of one skill tag: "Dry Eye " and "dry_eye" → "dry_eye".

    Onboarding specs write tags with underscores while owners type words with
    spaces in Settings; treating the two the same keeps them one skill.
    Returns "" for a blank tag.
    """
    return re.sub(r"[\s_]+", "_", skill.strip().lower()).strip("_")


def _normalize_skills(raw: Any) -> set[str]:
    """Turn a stored skills value into a set of canonical skill tags.

    Provider.skills_json is a JSON list in practice, but its column default is
    {} (an empty dict), so anything that isn't a list counts as no skills.
    """
    if not isinstance(raw, list):
        return set()
    return {tag for tag in (normalize_skill_tag(str(skill)) for skill in raw) if tag}


def service_required_skills(service: "ServiceCatalogItem") -> set[str]:
    """The skill tags a provider needs for this service (empty = anyone)."""
    return _normalize_skills(service.required_skills_json)


def provider_can_perform(provider: "Provider", service: "ServiceCatalogItem") -> bool:
    """True when the provider has every skill the service requires.

    This is the one booking rule both availability adapters apply, so a
    customer is never offered (or booked with) someone who doesn't do the
    service — e.g. a chiropractor for an acupuncture visit. Matching uses
    normalize_skill_tag, so case, spaces and underscores don't matter. A service with no required skills can be done
    by any provider.
    """
    return service_required_skills(service) <= _normalize_skills(provider.skills_json)


# Minutes of gap padded around every booking when generating slots and checking
# overlaps. Owner-adjustable (Appointment Booking → "Book on a calendar").
# Defaults to 0 — the vertical-flexible default, since in-office verticals (med
# spa, salon, dental, legal) book back-to-back. Field-service owners
# (HVAC/plumbing) set a gap explicitly; the seed business does so. The booking
# adapters read it via business_appointment_gap_min() — one source of truth.
DEFAULT_APPOINTMENT_GAP_MIN = 0


def business_appointment_gap_min(business: "Business | None") -> int:
    """Gap minutes enforced between a provider's consecutive bookings.

    Stored at settings_json.appointment_gap_min. Falls back to
    DEFAULT_APPOINTMENT_GAP_MIN for an absent/invalid value, and clamps negatives
    away (a negative gap would let bookings overlap).
    """
    if business is None:
        return DEFAULT_APPOINTMENT_GAP_MIN
    raw = (business.settings_json or {}).get("appointment_gap_min")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return DEFAULT_APPOINTMENT_GAP_MIN
    return int(raw) if raw >= 0 else DEFAULT_APPOINTMENT_GAP_MIN


def business_video_meeting_enabled(business: "Business | None") -> bool:
    """True when bookings should get a Google Meet video link.

    Stored at settings_json.video_meeting_enabled (default False). Only the
    GoogleCalendarAdapter acts on this — Meet links are minted by Google when
    the event is created, so it's a no-op for businesses on the native
    scheduler. Owner opt-in from Settings → Appointment Booking → "Book on a
    calendar", shown only once Google Calendar is connected.
    """
    if business is None:
        return False
    return bool((business.settings_json or {}).get("video_meeting_enabled"))


def business_booking_link_url(business: "Business | None") -> str | None:
    """The owner's booking link the AI may text, or None when not applicable.

    Returns a URL only in booking_link mode with booking_link_url set; the
    send_booking_link tool (chat + Vapi) is exposed only when this is non-None,
    so a half-configured feature is never surfaced.
    """
    if business_booking_mode(business) != "booking_link":
        return None
    url = ((business.settings_json or {}).get("booking_link_url") or "").strip()
    return url or None


# Which events alert the team, stored flat under settings_json (notify_on_*),
# the same pattern as booking_mode. Who gets them, and how, is the
# alert_recipients table (AlertRecipient); the old single
# settings_json.notification_phone was migrated into it on 2026-11-08.
DEFAULT_NOTIFY_ON_ESCALATION = True
DEFAULT_NOTIFY_ON_BOOKING = True
DEFAULT_NOTIFY_ON_LEAD = True
DEFAULT_NOTIFY_ON_EVERY_CONVERSATION = False
NOTIFY_EVENTS: tuple[str, ...] = ("escalation", "booking", "lead", "every_conversation")
# Events whose alert falls back to email when the text can't reach the owner.
# Only escalations: someone is waiting on a callback. A missed lead or booking
# text still shows in the dashboard (docs/plans/34-owner-alert-email-fallback.md, D3).
FALLBACK_EVENTS: frozenset[str] = frozenset({"escalation"})
# conversations.state_json key holding the trace of owner alerts that
# conversation triggered — written by app.services.owner_notifications.
OWNER_NOTIFICATIONS_KEY = "owner_notifications"
_NOTIFY_EVENT_DEFAULTS: dict[str, bool] = {
    "escalation": DEFAULT_NOTIFY_ON_ESCALATION,
    "booking": DEFAULT_NOTIFY_ON_BOOKING,
    "lead": DEFAULT_NOTIFY_ON_LEAD,
    "every_conversation": DEFAULT_NOTIFY_ON_EVERY_CONVERSATION,
}


# When the AI may ring the team live during a phone emergency
# (docs/plans/escalation.md, Phase 3), from settings_json.live_transfer.
# Off by default: it rings people's own phones.
LiveTransferMode = Literal["off", "after_hours", "always"]
LIVE_TRANSFER_MODES: tuple[LiveTransferMode, ...] = ("off", "after_hours", "always")
# When it may ring the team for a caller who asks to talk to a person, from
# settings_json.live_transfer_person. Kept separate from emergencies on
# purpose: an emergency is worth ringing someone's cell any time, but a
# routine "can I talk to someone" during the day is a text, so there's no
# "always" here (decided 2026-11-19).
LiveTransferPersonMode = Literal["off", "after_hours"]
LIVE_TRANSFER_PERSON_MODES: tuple[LiveTransferPersonMode, ...] = ("off", "after_hours")


def business_live_transfer(business: "Business | None") -> LiveTransferMode:
    """The business's live-transfer mode for emergencies, one of LIVE_TRANSFER_MODES; "off" when unset or unknown."""
    raw = ((business.settings_json or {}) if business else {}).get("live_transfer")
    return next((mode for mode in LIVE_TRANSFER_MODES if mode == raw), "off")


def business_live_transfer_person(business: "Business | None") -> LiveTransferPersonMode:
    """The live-transfer mode for "wants a person", one of LIVE_TRANSFER_PERSON_MODES; "off" when unset or unknown."""
    raw = ((business.settings_json or {}) if business else {}).get("live_transfer_person")
    return next((mode for mode in LIVE_TRANSFER_PERSON_MODES if mode == raw), "off")


def business_live_transfer_offered(business: "Business | None") -> bool:
    """True when either live-transfer setting is on: the phone assistant gets transfer_to_team."""
    return (
        business_live_transfer(business) != "off"
        or business_live_transfer_person(business) != "off"
    )


def business_notify_on(business: "Business | None", event: str) -> bool:
    """Whether the owner has opted into real-time SMS for `event`.

    `event` is one of NOTIFY_EVENTS. Missing keys fall back to each event's
    documented default rather than False, so existing businesses get the
    trust-critical alerts (escalation/booking/lead) without a Settings visit;
    "every_conversation" defaults off since it's the noisy one. Whether
    anything actually sends still depends on who is on the alert list
    (AlertRecipient); this function only answers "would the owner want it."
    """
    if business is None or event not in _NOTIFY_EVENT_DEFAULTS:
        return False
    raw = (business.settings_json or {}).get(f"notify_on_{event}")
    return raw if isinstance(raw, bool) else _NOTIFY_EVENT_DEFAULTS[event]


# ── Business & user ─────────────────────────────────────────────


class Business(Base, UUIDPKMixin, TimestampMixin):
    __tablename__ = "businesses"

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="America/Los_Angeles")
    vertical: Mapped[str] = mapped_column(String(64), nullable=False)  # e.g. "home_services"
    business_phone: Mapped[str | None] = mapped_column(String(32))
    plan: Mapped[str] = mapped_column(String(32), nullable=False, default="pilot")
    settings_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=default_business_settings
    )


class User(Base, UUIDPKMixin, TimestampMixin):
    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("business_id", "email", name="uq_users_business_email"),)

    business_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False, default="staff")  # owner | staff
    auth_provider_id: Mapped[str | None] = mapped_column(String(255))  # supabase user id
    # Avansa-staff impersonation flag. When true, the user may act as any
    # business via the X-Avansa-Acting-Business-Id header. See app/core/auth.py.
    platform_admin: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )


# ── Alert recipients ────────────────────────────────────────────

# sms_consent values. A person the owner adds must reply YES before getting
# any alert text (A2P 10DLC consent): pending until then, granted after,
# declined after STOP.
ALERT_SMS_CONSENT_STATES: tuple[str, ...] = ("pending", "granted", "declined")
# The most people one business can put on its alert list.
MAX_ALERT_RECIPIENTS = 10


class AlertRecipient(Base, UUIDPKMixin, TimestampMixin):
    """One person on a business's alert list: who gets escalation and other alerts, and how.

    Why a list: a crew has an owner, a dispatcher and techs, and each wants
    alerts differently. Alerts go to everyone at once; a live transfer
    (Phase 3) rings, in `position` order, only those with `takes_live_calls`
    (docs/plans/escalation.md, "One ordered list of people per business").
    Replaces the single `settings_json.notification_phone`.
    """

    __tablename__ = "alert_recipients"

    business_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    # Order on the list, 0 first. Live transfers ring in this order.
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    name: Mapped[str] = mapped_column(String(120), nullable=False)  # "Mike", "Sara (dispatch)"
    # E.164 mobile number, normalized when saved; None for an email-only person.
    phone: Mapped[str | None] = mapped_column(String(20), index=True)
    email: Mapped[str | None] = mapped_column(String(255))
    sms_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    email_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Rung for live emergency transfers (Phase 3). Must be a personal cell,
    # never the business's own forwarding line (a transfer loop).
    takes_live_calls: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # One of ALERT_SMS_CONSENT_STATES; texts go only when "granted".
    sms_consent: Mapped[str] = mapped_column(String(10), nullable=False, default="pending")
    sms_consent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # When the last "Reply YES" request was texted, so the UI can say "sent 5 min ago".
    consent_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EscalationClaimLink(Base, UUIDPKMixin, TimestampMixin):
    """One person's "Take it" link for one escalation, sent in their alert.

    Why per person: the link both opens the escalation without a login and
    says who tapped it, so the team learns "Tom is handling Jane Doe"
    (docs/plans/escalation.md, "Claiming"). Only a hash of the token is
    stored, so a database leak doesn't leak working links. A link works while
    the escalation is open and for at most CLAIM_LINK_LIFETIME.
    """

    __tablename__ = "escalation_claim_links"

    business_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    conversation_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    # The person it was sent to; None for the owner-login email fallback.
    recipient_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("alert_recipients.id", ondelete="SET NULL")
    )
    # Their name at send time ("Tom"; "Owner" for the email fallback), shown
    # as "Tom is handling it".
    recipient_name: Mapped[str] = mapped_column(String(120), nullable=False)
    # SHA-256 hex of the random token in the URL; the token itself is never stored.
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


# ── Customers ───────────────────────────────────────────────────


class Customer(Base, UUIDPKMixin, TimestampMixin):
    __tablename__ = "customers"

    business_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str | None] = mapped_column(String(255))
    phone: Mapped[str | None] = mapped_column(String(32), index=True)
    email: Mapped[str | None] = mapped_column(String(255))
    address: Mapped[str | None] = mapped_column(Text)
    preferences_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    external_ids_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    # When a team member said "this is a real contact" on someone the caller-type
    # filter hid (spam, vendor, ...). Set, the contact always shows in Contacts.
    confirmed_real_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Where the contact came from: one of CONTACT_SOURCES. Consent rules for
    # campaigns depend on it (imported contacts are email-only, never texted).
    source: Mapped[str] = mapped_column(
        String(16), nullable=False, default="conversation", server_default="conversation"
    )
    # The CSV import that created or last filled in this contact, if any.
    import_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("contact_imports.id", ondelete="SET NULL")
    )
    # The owner said this person is a past customer (on import): the Customer badge.
    is_past_customer: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    # Their last service date from the owner's file, when it had one; feeds "Last job".
    last_service_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# Why an address is on a business's email unsubscribe list.
#   link       — clicked the unsubscribe link (or the mail app's one-click button)
#   reply      — replied asking us to stop
#   bounce     — the address doesn't accept mail
#   complaint  — marked the email as spam
EMAIL_UNSUBSCRIBE_REASONS: tuple[str, ...] = ("link", "reply", "bounce", "complaint")


class EmailUnsubscribe(Base, UUIDPKMixin, TimestampMixin):
    """An address a business must never send campaign email to again.

    Per business (each business is its own sender), keyed on the lowercased
    address rather than a contact, so it survives deleting or merging the
    contact, like SmsOptOut does for numbers. Checked before every campaign
    send; it doesn't stop the AI answering an email the person sent us.
    """

    __tablename__ = "email_unsubscribes"
    __table_args__ = (UniqueConstraint("business_id", "email"),)

    business_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    email: Mapped[str] = mapped_column(String(255), nullable=False)  # lowercased
    reason: Mapped[str] = mapped_column(String(16), nullable=False)  # EMAIL_UNSUBSCRIBE_REASONS


# Where a campaign is.
#   sending — recipients are being emailed in batches (paused overnight)
#   sent    — every recipient was handled
#   paused  — stopped: spam complaints passed the limit, or the owner paused it
CAMPAIGN_STATUSES: tuple[str, ...] = ("sending", "sent", "paused")


class Campaign(Base, UUIDPKMixin, TimestampMixin):
    """One email an owner sends to a chosen set of contacts (Contacts M6).

    One-off by design: no schedules, sequences or automations
    (docs/plans/contacts-and-campaigns.md, scope line). The recipient list is
    snapshotted at creation in CampaignRecipient, then sent in batches by the
    scheduler within business hours.
    """

    __tablename__ = "campaigns"

    business_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    created_by_user_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    created_by_email: Mapped[str] = mapped_column(String(255), nullable=False)
    subject: Mapped[str] = mapped_column(String(200), nullable=False)
    # The owner's text; the legally required footer is added per recipient at send time.
    body: Mapped[str] = mapped_column(Text, nullable=False)
    # The contact filters used to pick recipients, for the record (stage, lost_reason, ...).
    filters_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="sending")  # CAMPAIGN_STATUSES
    paused_reason: Mapped[str | None] = mapped_column(Text)
    recipients_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sent_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    bounce_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    complaint_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CampaignRecipient(Base, UUIDPKMixin, TimestampMixin):
    """One person a campaign goes to, and what happened.

    Kept per address (not just per contact) because the weekly limit and the
    unsubscribe list are about addresses, and so the record survives the
    contact being deleted.
    """

    __tablename__ = "campaign_recipients"
    __table_args__ = (Index("ix_campaign_recipients_business_email_sent", "business_id", "email", "sent_at"),)

    campaign_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("campaigns.id", ondelete="CASCADE"), index=True
    )
    business_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    customer_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("customers.id", ondelete="SET NULL")
    )
    email: Mapped[str] = mapped_column(String(255), nullable=False)  # lowercased
    first_name: Mapped[str | None] = mapped_column(String(120))  # for "Hi <first name>,"
    # pending | sent | skipped | failed
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    # Why it was skipped or failed: unsubscribed | recently_emailed | send_error | ...
    skip_reason: Mapped[str | None] = mapped_column(String(32))
    resend_id: Mapped[str | None] = mapped_column(String(64))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# Where a contact came from.
#   conversation — the AI met them (call, chat)
#   import       — the owner's CSV upload
#   owner        — added by hand (reserved; no UI yet)
CONTACT_SOURCES: tuple[str, ...] = ("conversation", "import", "owner")


class ContactImport(Base, UUIDPKMixin, TimestampMixin):
    """One CSV upload of the owner's existing customer list (Contacts M4).

    Kept as the consent record for everyone it brought in: who uploaded it,
    when, and the exact confirmation they ticked (that these are their
    customers, contacted by email only). Campaigns check a contact's source
    against it, so it outlives any edits to the contacts themselves.
    """

    __tablename__ = "contact_imports"

    business_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    uploaded_by_user_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    # The uploader's email at the time, so the record still reads after they leave the team.
    uploaded_by_email: Mapped[str] = mapped_column(String(255), nullable=False)
    # The exact confirmation text the owner ticked (IMPORT_CONFIRMATION in services/contact_import.py).
    confirmation_text: Mapped[str] = mapped_column(Text, nullable=False)
    file_name: Mapped[str | None] = mapped_column(String(255))
    # The owner said everyone in the file is a past customer.
    past_customers: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    rows_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)  # new contacts
    updated_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)  # matched, gaps filled
    skipped_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)  # no usable phone or email


# What kind of caller a conversation was, as the background classifier judged
# it (app/agents/caller_type.py). Drives which people the Contacts page hides.
#   prospect          — wants service or asks about it
#   existing_customer — says the business has worked for them before
#   spam              — robocall, scam, recorded message
#   vendor            — selling something to the business (SEO, suppliers)
#   wrong_number      — meant to reach someone else
#   job_seeker        — asking about work at the business
#   unsure            — none of the above clearly fits
CALLER_TYPES: tuple[str, ...] = (
    "prospect",
    "existing_customer",
    "spam",
    "vendor",
    "wrong_number",
    "job_seeker",
    "unsure",
)
# Caller types that aren't real contacts: a person whose conversations are all
# one of these is hidden from Contacts (shown under "Filtered").
NON_CONTACT_CALLER_TYPES: tuple[str, ...] = ("spam", "vendor", "wrong_number", "job_seeker")


# Who changed a contact field. "owner" covers any signed-in team member (owner
# or staff) editing from the dashboard; "ai" is the receptionist's
# update_customer_contact tool.
CONTACT_EDITORS: tuple[str, ...] = ("owner", "ai")
# The contact fields whose changes are recorded in ContactEdit.
CONTACT_EDITABLE_FIELDS: tuple[str, ...] = ("name", "phone", "email", "address")


class ContactEdit(Base, UUIDPKMixin, TimestampMixin):
    """One change to one field of a contact (a `Customer` row): the edit history.

    PRD §11 asks for a full audit trail. A misheard name fixed by the owner,
    or a caller correcting their own number with the AI, should both be
    traceable, so the contact page shows who changed what and when. Deleting
    the contact deletes its history with it (the person asked to be forgotten).
    """

    __tablename__ = "contact_edits"

    business_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    customer_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("customers.id", ondelete="CASCADE"), index=True
    )
    # One of CONTACT_EDITORS.
    edited_by: Mapped[str] = mapped_column(String(16), nullable=False)
    # The signed-in user who made an "owner" edit; None for the AI.
    edited_by_user_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    # Email of that user at the time, so the history still reads after they leave the team.
    edited_by_email: Mapped[str | None] = mapped_column(String(255))
    # One of CONTACT_EDITABLE_FIELDS.
    field: Mapped[str] = mapped_column(String(32), nullable=False)
    old_value: Mapped[str | None] = mapped_column(Text)
    new_value: Mapped[str | None] = mapped_column(Text)


# Stored in SmsOptOut.from_number when we don't know which Avansa number the
# STOP was sent to (a webhook missing `To`, or dev with Twilio unconfigured).
# The read path treats it as matching every sending number, so an unknown
# receiver always produces the broadest opt-out rather than a silently narrow
# one — never text someone because we failed to record where they opted out.
ALL_SENDING_NUMBERS = "*"


class SmsOptOut(Base, UUIDPKMixin, TimestampMixin):
    """A standing STOP request, keyed on the pair of phone numbers involved.

    Deliberately NOT business-scoped and NOT a flag on Customer. US carriers
    enforce opt-out on the (sending number, recipient number) pair, so that pair
    is the only key whose semantics match what actually happens on the wire.
    Keying on the phone number rather than a Customer row also means an opt-out
    survives duplicate customer records for one person, which the exact-string
    phone match in lead_tools can create.

    While every business texts from one shared Avansa number, a row here blocks
    that number platform-wide — which is what the carrier does regardless of
    what we store. Once businesses have their own numbers, new rows carry that
    number and the opt-out scopes to it, again matching the carrier.
    """

    __tablename__ = "sms_opt_outs"
    __table_args__ = (UniqueConstraint("phone", "from_number"),)

    # The customer's number that sent STOP, normalized to E.164 (+14255550100).
    phone: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    # The Avansa number the STOP was sent to, E.164, or ALL_SENDING_NUMBERS ("*")
    # when unknown. Never null — a NULL here would defeat the unique constraint
    # (Postgres treats NULLs as distinct) and let repeated STOPs pile up rows.
    from_number: Mapped[str] = mapped_column(String(32), nullable=False, index=True)


class SmsDeliveryReceipt(Base, UUIDPKMixin, TimestampMixin):
    """Maps a sent SMS's Twilio message SID back to the conversation whose
    owner-alert trace it belongs to.

    Twilio's status callback carries only the message SID — nothing that
    identifies our conversation — so this is a plain lookup index, written at
    send time (see app.services.owner_notifications). No business_id column,
    same as Message: tenant scoping comes from the conversation it points to.
    """

    __tablename__ = "sms_delivery_receipts"

    # Twilio message SID (SM + 32 hex chars); unique because Twilio issues one
    # per outbound message.
    sid: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    conversation_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )


# ── Conversations & messages ────────────────────────────────────


class Conversation(Base, UUIDPKMixin, TimestampMixin):
    __tablename__ = "conversations"

    business_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    customer_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("customers.id", ondelete="SET NULL")
    )
    customer: Mapped["Customer | None"] = relationship(
        "Customer", lazy="raise", foreign_keys=[customer_id]
    )
    # A name the customer gave during this conversation when no Customer could
    # be linked (Customers are deduped by phone, so a name with no phone can't
    # create one). Display-only fallback for customer_name; a linked
    # Customer's name always wins. Never used for matching or dedup.
    captured_name: Mapped[str | None] = mapped_column(String(255))
    lead_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("leads.id", ondelete="SET NULL")
    )
    # One of CALLER_TYPES, or None while not yet classified (or the customer
    # never said anything). A real column, not state_json, because the
    # Contacts list filters on it.
    caller_type: Mapped[str | None] = mapped_column(String(24))
    # The classifier's one-sentence reason, shown next to a hidden contact.
    caller_type_reason: Mapped[str | None] = mapped_column(Text)
    channel: Mapped[str] = mapped_column(String(16), nullable=False)  # chat | phone | sms
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="open")
    external_thread_id: Mapped[str | None] = mapped_column(String(255), index=True)
    # Escalation — "a human needs to get back to this customer". Deliberately
    # NOT a `status` value: `status` is the phone-session lifecycle field and is
    # overwritten with "closed" at end of call (api/v1/vapi.py), which would
    # erase an escalation seconds after the most common case (a handoff at the
    # end of a call). Separate columns also keep "call closed AND needs human"
    # representable. Written by the handoff_to_human tool; cleared by an owner.
    escalation_status: Mapped[str | None] = mapped_column(String(16), index=True)
    # None = nothing needed | needs_review | handled
    escalation_trigger: Mapped[str | None] = mapped_column(String(32))
    # Why the agent escalated, as a countable value:
    #   customer_requested — the customer asked for a person
    #   agent_judgment     — the agent decided one was needed (complaint,
    #                        out of scope, unresolved upset, its own uncertainty)
    escalation_reason: Mapped[str | None] = mapped_column(Text)
    # The agent's own sentence on what to follow up about ("wants to dispute
    # last month's invoice"). Display only — never filtered or aggregated on.
    escalation_handled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # When an owner marked it handled. None while it still needs review.
    # Who took the open escalation through a claim link ("Tom"), so the rest
    # of the team knows not to call too. A copy of the person's name, kept
    # even if they're later removed from the alert list. Cleared when a new
    # escalation opens on this conversation.
    escalation_claimed_by: Mapped[str | None] = mapped_column(String(120))
    escalation_claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The EscalationClaimLink used, so a second tap by the same person is
    # recognized even when two people share a name. No FK: display history only.
    escalation_claimed_via: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    # When the current escalation opened (or was upgraded to an emergency).
    # The web chat uses it to tell the customer, after a few minutes with no
    # one joining, that the team will call back instead.
    escalated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Web chat takeover: the person who joined the chat ("Tom"). While set,
    # the AI stays silent and their replies reach the customer's widget.
    # Cleared by "Hand back to AI".
    taken_over_by: Mapped[str | None] = mapped_column(String(120))
    taken_over_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The claim link the person joined through (None when joined from the
    # Inbox while signed in); only that link may reply. No FK: it's a check.
    taken_over_via: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    # Last time the customer's chat widget checked for new messages, so the
    # team can see whether the customer is still on the page.
    visitor_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    system_prompt: Mapped[str | None] = mapped_column(Text)
    state_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)

    messages: Mapped[list["Message"]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
        order_by="Message.created_at",
    )

    @property
    def customer_name(self) -> str | None:
        """The linked Customer's name, else the name captured without a phone."""
        customer = self.__dict__.get("customer")
        if customer and customer.name:
            return customer.name
        return self.captured_name

    @property
    def customer_phone(self) -> str | None:
        customer = self.__dict__.get("customer")
        return customer.phone if customer else None

    @property
    def latest_message_body(self) -> str | None:
        messages = self.__dict__.get("messages")
        if not messages:
            return None
        return messages[-1].body

    @property
    def sentiment(self) -> dict[str, Any] | None:
        """Cached customer-sentiment read, or None if never scored.

        Written by ``app.agents.sentiment.ensure_conversation_sentiment`` under
        ``state_json["sentiment"]``; see that module for the shape. Unlike the
        relationship-backed properties above, ``state_json`` is a plain column
        and is always loaded, so this reads it directly.
        """
        return (self.state_json or {}).get("sentiment")

    @property
    def owner_notifications(self) -> list[dict[str, Any]]:
        """Owner SMS alerts this conversation triggered, oldest first.

        Each entry is {event, to, status, sid, error, sent_at}; see
        ``app.services.owner_notifications`` for what `status` can mean.
        """
        return (self.state_json or {}).get(OWNER_NOTIFICATIONS_KEY, [])


# The latest time handed out by next_message_time() in this process.
_last_message_time: datetime | None = None


def next_message_time() -> datetime:
    """A creation time for a new message, strictly later than the last one.

    Messages are read back ordered by `created_at`. The database default is
    the transaction's start time, so every message saved in one request (a
    web chat's greeting, the customer's message and the reply; a whole phone
    transcript at the end of the call) used to get the same time, and their
    order fell back to whatever Postgres returned. Stamping each one in
    Python, in the order they're added, and nudging forward by a microsecond
    when the clock hasn't moved, keeps them in the order they were said.

    Returns an aware UTC datetime. Per process only, which is enough: the
    rows that need ordering against each other are saved by one request.
    """
    global _last_message_time
    stamp = datetime.now(UTC)
    if _last_message_time is not None and stamp <= _last_message_time:
        stamp = _last_message_time + timedelta(microseconds=1)
    _last_message_time = stamp
    return stamp


class Message(Base, UUIDPKMixin, TimestampMixin):
    __tablename__ = "messages"

    # Overrides TimestampMixin's created_at to add a per-message Python-side
    # time (see next_message_time); the database default stays as a fallback
    # for rows inserted outside the ORM.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        default=next_message_time,
    )

    conversation_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    direction: Mapped[str] = mapped_column(String(8), nullable=False)  # in | out
    sender_type: Mapped[str] = mapped_column(String(16), nullable=False)  # customer | ai | owner
    # For a person's reply in a taken-over chat, their name ("Tom"), shown in
    # the widget. None for customer and AI messages.
    sender_name: Mapped[str | None] = mapped_column(String(120))
    body: Mapped[str] = mapped_column(Text, nullable=False)
    tool_calls_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # The provider's id for a message that arrived from outside (Resend's id
    # for a received email), unique so a retried webhook isn't saved twice.
    # None for chat, call and AI messages.
    external_id: Mapped[str | None] = mapped_column(String(64), unique=True)

    conversation: Mapped[Conversation] = relationship(back_populates="messages")


# ── Leads ───────────────────────────────────────────────────────

# Where a service request stands. The AI sets new / booked; the
# owner taps the rest from the lead page (Contacts M3), since in most booking
# modes the job happens outside Avansa and we'd never learn the outcome.
#   new       — asked for service, nothing scheduled
#   booked    — a visit or job is scheduled
#   quoted    — got an estimate, hasn't decided
#   completed — the work was done
#   lost      — didn't go ahead (see LOST_REASONS)
# (A legacy "qualified" stage meant the same as new; nothing set it, and a
# 2026-11-30 data migration folded the last rows into "new".)
LEAD_STAGES: tuple[str, ...] = ("new", "booked", "quoted", "completed", "lost")
# Why a lead was lost, picked by the owner when marking it Lost.
#   price            — too expensive
#   competitor       — went with someone else
#   estimate_only    — just wanted an estimate
#   decided_not_to   — timing, sold the house, fixed it themselves
#   no_response      — never responded
#   out_of_scope     — outside the service area, or a service not offered
#   other            — anything else (lost_note says what)
LOST_REASONS: tuple[str, ...] = (
    "price",
    "competitor",
    "estimate_only",
    "decided_not_to",
    "no_response",
    "out_of_scope",
    "other",
)


class Lead(Base, UUIDPKMixin, TimestampMixin):
    __tablename__ = "leads"

    business_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    customer_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("customers.id", ondelete="SET NULL")
    )
    customer: Mapped["Customer | None"] = relationship(
        "Customer", lazy="raise", foreign_keys=[customer_id]
    )
    stage: Mapped[str] = mapped_column(String(32), nullable=False, default="new")  # LEAD_STAGES
    # When `stage` last changed; drives "quoted, no answer for 2+ days".
    # None for leads from before this column (2026-11-16) whose stage hasn't moved since.
    stage_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # One of LOST_REASONS when stage is "lost", else None.
    lost_reason: Mapped[str | None] = mapped_column(String(32))
    # The owner's optional note on a lost lead ("went with a cheaper quote from ABC").
    lost_note: Mapped[str | None] = mapped_column(Text)
    service_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("service_catalog_items.id", ondelete="SET NULL")
    )
    service: Mapped["ServiceCatalogItem | None"] = relationship(
        "ServiceCatalogItem", lazy="raise", foreign_keys=[service_id]
    )
    source: Mapped[str | None] = mapped_column(String(64))  # web_chat, phone, sms, etc.
    intake_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    conversation_summary: Mapped[str | None] = mapped_column(Text)
    # Timestamp of the last summary write — drives the freshness check in
    # ensure_lead_summary so post-booking chat turns trigger a regeneration.
    conversation_summary_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    score: Mapped[int | None] = mapped_column(Integer)

    @property
    def service_name(self) -> str | None:
        service = self.__dict__.get("service")
        return service.name if service else None


# ── Service catalog & providers ─────────────────────────────────


class ServiceCatalogItem(Base, UUIDPKMixin, TimestampMixin):
    __tablename__ = "service_catalog_items"

    business_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    duration_min: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    price_range_min: Mapped[float | None] = mapped_column(Numeric(10, 2))
    price_range_max: Mapped[float | None] = mapped_column(Numeric(10, 2))
    # What the price covers, when it isn't the whole cost, e.g. "diagnostic visit
    # only; parts and labor quoted on site". The agent says it with the price.
    # None means the price needs no explaining.
    price_note: Mapped[str | None] = mapped_column(String(200))
    intake_schema_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    resources_required_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict
    )
    # Skills a provider must have to be booked for this service, e.g.
    # ["dry_eye"]. Picked by the owner from the skills their providers already
    # list (Provider.skills_json). Empty means any provider can do it, which is
    # also what every service had before this field existed.
    required_skills_json: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )


class Provider(Base, UUIDPKMixin, TimestampMixin):
    __tablename__ = "providers"

    business_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    calendar_external_id: Mapped[str | None] = mapped_column(String(255))  # Google Calendar id
    skills_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    home_base_address: Mapped[str | None] = mapped_column(Text)


class ProviderAvailability(Base, UUIDPKMixin, TimestampMixin):
    __tablename__ = "provider_availability"

    provider_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("providers.id", ondelete="CASCADE"), index=True
    )
    weekday: Mapped[int] = mapped_column(Integer, nullable=False)  # 0=Mon, 6=Sun
    start_time: Mapped[time] = mapped_column(Time, nullable=False)
    end_time: Mapped[time] = mapped_column(Time, nullable=False)
    exceptions_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)


# ── Bookings ────────────────────────────────────────────────────


class Booking(Base, UUIDPKMixin, TimestampMixin):
    __tablename__ = "bookings"

    business_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    # Loaded so booking responses carry the tenant's timezone — the dashboard
    # renders times in business-local rather than the server's timezone (which
    # is UTC on Vercel/Railway and was producing 9pm-instead-of-2pm display bugs).
    business: Mapped["Business"] = relationship(
        "Business", lazy="raise", foreign_keys=[business_id]
    )
    lead_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("leads.id", ondelete="SET NULL")
    )
    customer_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("customers.id", ondelete="SET NULL")
    )
    customer: Mapped["Customer | None"] = relationship(
        "Customer", lazy="raise", foreign_keys=[customer_id]
    )
    service_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("service_catalog_items.id", ondelete="SET NULL")
    )
    service: Mapped["ServiceCatalogItem | None"] = relationship(
        "ServiceCatalogItem", lazy="raise", foreign_keys=[service_id]
    )
    provider_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("providers.id", ondelete="SET NULL")
    )
    provider: Mapped["Provider | None"] = relationship(
        "Provider", lazy="raise", foreign_keys=[provider_id]
    )
    start_time: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    end_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="scheduled")
    # scheduled | completed | cancelled | no_show
    external_system: Mapped[str | None] = mapped_column(String(64))  # google_calendar, etc.
    external_booking_id: Mapped[str | None] = mapped_column(String(255), index=True)
    sync_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    # pending | synced | error
    # Human-readable explanation when sync_status="error" so the UI can show
    # the owner *why* the booking didn't make it to the external calendar.
    sync_error_reason: Mapped[str | None] = mapped_column(Text)
    # Google Meet (or other) video-call link, set when the business has video
    # meetings enabled and the booking syncs to Google Calendar. Null for
    # in-person bookings and for businesses that haven't opted in.
    meeting_url: Mapped[str | None] = mapped_column(Text)
    owner_approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    @property
    def customer_name(self) -> str | None:
        customer = self.__dict__.get("customer")
        return customer.name if customer else None

    @property
    def customer_phone(self) -> str | None:
        customer = self.__dict__.get("customer")
        return customer.phone if customer else None

    @property
    def customer_address(self) -> str | None:
        customer = self.__dict__.get("customer")
        return customer.address if customer else None

    @property
    def service_name(self) -> str | None:
        service = self.__dict__.get("service")
        return service.name if service else None

    @property
    def provider_name(self) -> str | None:
        provider = self.__dict__.get("provider")
        return provider.name if provider else None

    @property
    def business_timezone(self) -> str | None:
        # Same lazy-safe pattern as the other relationship-derived properties:
        # return None if `business` wasn't selectinload-ed by the endpoint, so
        # forgetting the load surfaces as a null in the API response rather
        # than a SQLAlchemy "lazy load not allowed" exception.
        business = self.__dict__.get("business")
        return business.timezone if business else None


# ── Follow-ups ──────────────────────────────────────────────────


class Followup(Base, UUIDPKMixin, TimestampMixin):
    __tablename__ = "followups"

    business_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    lead_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("leads.id", ondelete="SET NULL")
    )
    booking_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("bookings.id", ondelete="SET NULL")
    )
    trigger_type: Mapped[str] = mapped_column(String(64), nullable=False)
    # missed_call_recovery | quote_followup | appointment_reminder | review_request
    channel: Mapped[str] = mapped_column(String(16), nullable=False)  # sms | email | phone
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    # pending | approved | sent | dismissed | failed
    message_template_id: Mapped[str | None] = mapped_column(String(128))
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# ── Scheduled jobs ──────────────────────────────────────────────

# Lifecycle of a ScheduledTask row, written by app.services.scheduler:
#   pending → running → done | skipped | failed
#   running → lost      (cut off by a restart and not safe to run again)
#   running → pending   (cut off before it did anything, kind marked safe to rerun)
SCHEDULED_TASK_STATUSES: tuple[str, ...] = (
    "pending",
    "running",
    "done",
    "skipped",
    "failed",
    "lost",
)


class ScheduledTask(Base, UUIDPKMixin, TimestampMixin):
    """One job to run at a set time, such as "re-alert the team if nobody claimed Jane's escalation".

    Why: some work can't happen inside the request that asks for it. A
    re-alert is due 10 minutes after an escalation, a reminder 24 hours
    before a booking, a transcript purge 7 days after a call. The row is the
    schedule, so a redeploy loses nothing: `app.services.scheduler` runs
    whatever came due while the API was down on its next check. Each job's
    handler checks at run time that the job still applies (the escalation may
    already be claimed), so nothing has to cancel a task when things change.
    Ported from the Avansa assistant's scheduler (docs/ARCHITECTURE.md,
    "Scheduled jobs").
    """

    __tablename__ = "scheduled_tasks"

    # The business the job is for; None for a job across all businesses
    # (e.g. the 7-day transcript purge). Deleting a business deletes its jobs.
    business_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    # Which registered handler runs it, e.g. "escalation_realert".
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    # When it's due, stored as UTC; it runs on the first check at or after this.
    run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # What the handler needs to find its subject and re-check it, e.g.
    # {"conversation_id": "<uuid>"}. JSON-serializable.
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    # One of SCHEDULED_TASK_STATUSES.
    status: Mapped[str] = mapped_column(String(10), nullable=False, default="pending")
    # What the handler reported ("re-alert sent", "already claimed"), the
    # error if it raised, or "committed" while a running job has saved an effect.
    outcome: Mapped[str | None] = mapped_column(Text)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # The scheduler's one hot query: pending rows by due time.
    __table_args__ = (Index("ix_scheduled_tasks_due", "status", "run_at"),)


# ── Agents ──────────────────────────────────────────────────────


class Agent(Base, UUIDPKMixin, TimestampMixin):
    __tablename__ = "agents"
    __table_args__ = (UniqueConstraint("business_id", "type", name="uq_agents_business_type"),)

    business_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    # concierge | qualification | booking | followup
    instructions: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Per-business intake questions. Replaces the hardcoded intake block in the
    # concierge system prompt when set; otherwise the template falls back to a
    # generic default. Editable from Settings → AI Receptionist.
    intake_instructions: Mapped[str | None] = mapped_column(Text, nullable=True)
    opening_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    use_knowledge: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    tone: Mapped[str] = mapped_column(String(64), nullable=False, default="friendly_concise")
    voice_agent_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


# ── Knowledge ───────────────────────────────────────────────────


class KnowledgeSource(Base, UUIDPKMixin, TimestampMixin):
    __tablename__ = "knowledge_sources"

    business_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)  # pdf | url | text
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    # pending | indexing | indexed | failed | crawling
    source_uri: Mapped[str | None] = mapped_column(
        Text
    )  # URL for url type; original filename for pdf
    content: Mapped[str | None] = mapped_column(Text)  # fetched/extracted text for all types
    crawl_mode: Mapped[str] = mapped_column(String(32), nullable=False, server_default="exact")
    # exact | path | domain
    crawl_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)

    chunks: Mapped[list["KnowledgeChunk"]] = relationship(
        back_populates="source", cascade="all, delete-orphan"
    )


class KnowledgeChunk(Base, UUIDPKMixin, TimestampMixin):
    __tablename__ = "knowledge_chunks"

    source_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("knowledge_sources.id", ondelete="CASCADE"), index=True
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    # 1536 matches OpenAI text-embedding-3-small. If we change embedder, change here + migrate.
    embedding: Mapped[list[float] | None] = mapped_column(Vector(1536))
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)

    source: Mapped[KnowledgeSource] = relationship(back_populates="chunks")


# ── Integrations ────────────────────────────────────────────────


class Integration(Base, UUIDPKMixin, TimestampMixin):
    """Per-business OAuth credentials for external calendar / CRM systems."""

    __tablename__ = "integrations"
    __table_args__ = (UniqueConstraint("business_id", "provider"),)

    business_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    provider: Mapped[str] = mapped_column(String(64), nullable=False)  # google_calendar
    access_token: Mapped[str] = mapped_column(Text, nullable=False)
    refresh_token: Mapped[str | None] = mapped_column(Text)
    token_expiry: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    calendar_id: Mapped[str | None] = mapped_column(String(255))  # defaults to "primary"
    # GCal push-notification subscription state (V1.5 reverse sync).
    # Keys: channel_id (str), resource_id (str), expiry_ms (int epoch-ms), last_sync_at (ISO str).
    push_config_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


# ── Tool logs ───────────────────────────────────────────────────


class ToolLog(Base, UUIDPKMixin, TimestampMixin):
    __tablename__ = "tool_logs"

    business_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    tool_name: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    input_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    output_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)


# Re-export everything for Alembic autogenerate and seed.py imports.
__all__ = [
    "ALL_SENDING_NUMBERS",
    "Agent",
    "Booking",
    "Business",
    "Conversation",
    "Customer",
    "Followup",
    "Integration",
    "KnowledgeChunk",
    "KnowledgeSource",
    "Lead",
    "Message",
    "Provider",
    "ProviderAvailability",
    "ServiceCatalogItem",
    "SmsOptOut",
    "ToolLog",
    "User",
]
