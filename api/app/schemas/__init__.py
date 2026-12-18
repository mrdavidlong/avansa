"""Pydantic v2 request/response schemas.

Schemas are intentionally simpler than the ORM — they expose only what the
API needs to round-trip. Add nested schemas as the API surface grows.
"""

from datetime import datetime, time
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, Field

from app.models import normalize_skill_tag

# ── Base ─────────────────────────────────────────────────────────


class ORMSchema(BaseModel):
    """Read-side schema that loads cleanly from a SQLAlchemy ORM row."""

    model_config = ConfigDict(from_attributes=True)


# ── Business / user ──────────────────────────────────────────────


class BusinessRead(ORMSchema):
    id: UUID
    name: str
    timezone: str
    vertical: str
    business_phone: str | None
    plan: str
    settings_json: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class BusinessUpdate(BaseModel):
    name: str | None = None
    timezone: str | None = None
    business_phone: str | None = None
    settings_json: dict[str, Any] | None = None


class BusinessCreate(BaseModel):
    """Admin-only create — see api/app/api/v1/admin.py."""

    name: str = Field(min_length=1, max_length=200)
    vertical: str = Field(min_length=1, max_length=64)
    timezone: str = "America/Los_Angeles"
    business_phone: str | None = None
    plan: str = "pilot"
    settings_json: dict[str, Any] = Field(default_factory=dict)


class UserRead(ORMSchema):
    id: UUID
    business_id: UUID
    email: EmailStr
    role: Literal["owner", "staff"]
    platform_admin: bool = False
    created_at: datetime


class UserInviteRequest(BaseModel):
    """Request body for inviting a user (owner via admin, staff via team)."""

    email: EmailStr
    role: Literal["owner", "staff"] = "staff"


class UserInviteResponse(BaseModel):
    """Result of an invite — includes a magic link for the ops fallback path
    when Supabase isn't configured (local dev) or didn't return one."""

    user: UserRead
    invite_url: str | None = None
    via_stub: bool = False
    # True when the email already had a user row for this business, so no new
    # invite was issued (the call is idempotent).
    already_member: bool = False
    # True when Supabase already had an auth identity for this email (e.g. the
    # user was removed from this business and re-invited). The membership is
    # re-created. Because Supabase can't re-invite an existing identity, we send
    # a password-reset email instead (see ``recovery_sent``).
    already_registered: bool = False
    # True when, on the already_registered path, a password-reset email was sent
    # so the invitee still receives a fresh, working set-password link.
    recovery_sent: bool = False


class MembershipRead(BaseModel):
    """One business the current user belongs to, with their role there. Drives
    the non-admin business switcher when a user is a member of more than one."""

    business_id: UUID
    business_name: str
    role: Literal["owner", "staff"]


class MeRead(BaseModel):
    """What the frontend gets from GET /api/v1/me.

    ``home_business_id`` is the user's own membership; ``acting_business_id``
    is the business the request is currently scoped to (differs from home when
    a platform admin impersonates a tenant, or a multi-business user switches
    among their own). ``memberships`` lists the businesses the user belongs to.
    """

    id: UUID
    email: EmailStr
    role: Literal["owner", "staff"]
    platform_admin: bool
    home_business_id: UUID
    acting_business_id: UUID
    memberships: list[MembershipRead] = []


class PaginatedBusinesses(BaseModel):
    """Admin paginated list of businesses."""

    items: list[BusinessRead]
    total: int
    limit: int
    offset: int


# ── Customer ─────────────────────────────────────────────────────


class CustomerBase(BaseModel):
    name: str | None = None
    phone: str | None = None
    email: EmailStr | None = None
    address: str | None = None


class CustomerCreate(CustomerBase):
    pass


class CustomerRead(ORMSchema, CustomerBase):
    id: UUID
    business_id: UUID
    preferences_json: dict[str, Any]
    created_at: datetime


# ── Contacts (the Contacts page) ─────────────────────────────────

# How far a contact's most recent request got; None when they have no
# conversation or lead at all (docs/plans/contacts-and-campaigns.md).
ContactStage = Literal["contacted", "lead", "booked", "quoted", "completed", "lost"]


class ContactRow(BaseModel):
    """One contact as the list shows it: their details plus derived stage and dates."""

    id: UUID
    name: str | None
    phone: str | None  # E.164
    email: str | None
    address: str | None
    created_at: datetime
    source: str  # conversation | import | owner (app.models.CONTACT_SOURCES)
    stage: ContactStage | None
    stage_changed_at: datetime | None  # when their latest lead's stage last changed
    lost_reason: str | None  # their latest lead's lost reason, when Lost
    is_customer: bool  # work completed, or said they're a past customer: the Customer badge
    # Hidden from the list: every conversation was spam, a vendor, a wrong
    # number or a job seeker, and no team member said they're real.
    is_filtered: bool
    last_contact_at: datetime | None  # when their most recent conversation started
    last_job_at: datetime | None  # start of their most recent completed booking
    latest_service: str | None  # service on their most recent lead, e.g. "AC repair"


class ContactListRead(BaseModel):
    """A page of contacts plus the counts behind the filter chips."""

    contacts: list[ContactRow]
    total: int  # contacts matching the current filters (for paging)
    all_count: int  # every visible contact matching the search, any stage
    filtered_count: int  # contacts hidden as spam, vendors, wrong numbers, job seekers
    quote_waiting_count: int  # quoted 2+ days ago with no answer: the follow-up list
    past_appointment_count: int  # Booked, visit ended, no outcome recorded yet
    customer_count: int  # contacts with the Customer badge
    stage_counts: dict[str, int]  # stage name -> number of contacts in it


class ContactConversationRead(BaseModel):
    """One conversation on a contact's page."""

    id: UUID
    channel: str  # chat | phone | sms
    status: str
    created_at: datetime
    lead_id: UUID | None
    escalation_status: str | None
    # What kind of caller it was (app.models.CALLER_TYPES); None if not classified.
    caller_type: str | None
    caller_type_reason: str | None  # the classifier's one-sentence reason
    # Messages left; 0 once the 7-day transcript purge has run (ARCHITECTURE §11)
    # or when nothing was saved.
    message_count: int


class ContactLeadRead(BaseModel):
    """One service request on a contact's page."""

    id: UUID
    stage: str
    service_name: str | None
    conversation_summary: str | None  # survives the transcript purge
    created_at: datetime


class ContactBookingRead(BaseModel):
    """One booking on a contact's page."""

    id: UUID
    start_time: datetime
    status: str
    service_name: str | None
    business_timezone: str  # IANA zone, so the page shows the business's local time


class ContactEditRead(ORMSchema):
    """One entry in a contact's edit history."""

    id: UUID
    edited_by: Literal["owner", "ai"]
    edited_by_email: str | None
    field: str
    old_value: str | None
    new_value: str | None
    created_at: datetime


class ContactDetailRead(ContactRow):
    """Everything the contact page shows about one person."""

    conversations: list[ContactConversationRead]
    leads: list[ContactLeadRead]
    bookings: list[ContactBookingRead]
    edits: list[ContactEditRead]  # newest first


class ContactMergeRequest(BaseModel):
    """Merge another contact into this one. Fields listed in take_from_other use
    the other contact's value; the rest keep this contact's (empty ones are filled)."""

    other_id: UUID
    take_from_other: list[Literal["name", "phone", "email", "address"]] = Field(default_factory=list)


class ImportRowRead(BaseModel):
    """One row of an import preview the owner should look at."""

    line: int  # the line in their file (the header is line 1)
    name: str | None
    phone: str | None  # E.164
    email: str | None
    outcome: Literal["new", "update", "possible_duplicate", "skip"]
    note: str | None  # why it's skipped, or which value wasn't usable
    match_name: str | None  # the contact it matches or resembles


class ImportPreviewRead(BaseModel):
    """What importing a file would do, before anything is saved."""

    headers: list[str]  # the file's column names
    mapping: dict[str, str | None]  # contact field -> the column it reads from
    rows_total: int
    new_count: int  # rows that would add a contact
    update_count: int  # rows matching a contact already here (gaps get filled)
    possible_duplicate_count: int  # same phone, different name: owner decides
    skip_count: int  # no usable phone or email
    possible_duplicates: list[ImportRowRead]  # the first 50
    skipped: list[ImportRowRead]  # the first 50
    confirmation_text: str  # what the owner must tick before importing


class ContactImportRead(ORMSchema):
    """The result of an import."""

    id: UUID
    rows_total: int
    created_count: int
    updated_count: int
    skipped_count: int
    created_at: datetime


class ContactUpdate(BaseModel):
    """An owner's edit to a contact. Send only the fields that changed; null clears one."""

    name: str | None = None
    phone: str | None = None  # any common format; stored as E.164
    email: EmailStr | None = None
    address: str | None = None


# ── Conversation / message ───────────────────────────────────────


class MessageRead(ORMSchema):
    id: UUID
    conversation_id: UUID
    direction: Literal["in", "out"]
    sender_type: Literal["customer", "ai", "owner"]
    sender_name: str | None = None  # the person's name on an "owner" reply ("Tom")
    body: str
    tool_calls_json: dict[str, Any] | None
    created_at: datetime


class MessageCreate(BaseModel):
    direction: Literal["in", "out"]
    sender_type: Literal["customer", "ai", "owner"]
    body: str
    tool_calls_json: dict[str, Any] | None = None


class ConversationSentimentRead(BaseModel):
    """Cached customer-sentiment read for one conversation.

    Every field is optional on purpose. This is deserialized out of the
    schemaless ``conversations.state_json`` column, so a partial or legacy blob
    must degrade to a half-filled card rather than 500 the inbox. Consumers
    treat an unrecognized ``label`` as "no badge".
    """

    label: str | None = None  # positive | neutral | negative
    score: int | None = None  # 0-100; 0 = very negative, 50 = neutral
    reason: str | None = None  # one sentence; display only, never filtered on
    prompt_version: int | None = None  # which scorer prompt produced this read
    updated_at: datetime | None = None  # when this read was generated


class ConversationRead(ORMSchema):
    id: UUID
    business_id: UUID
    customer_id: UUID | None
    customer_name: str | None = None
    customer_phone: str | None = None
    lead_id: UUID | None
    latest_message_body: str | None = None
    channel: Literal["chat", "phone", "sms", "email"]
    status: str
    external_thread_id: str | None
    sentiment: ConversationSentimentRead | None = None
    escalation_status: str | None = None  # None | needs_review | handled
    escalation_trigger: str | None = None  # customer_requested | agent_judgment | emergency
    escalation_reason: str | None = None  # the agent's own sentence; display only
    escalation_handled_at: datetime | None = None
    escalation_claimed_by: str | None = None  # who took it via a claim link ("Tom")
    escalation_claimed_at: datetime | None = None
    taken_over_by: str | None = None  # who is in the web chat with the customer ("Tom"), if anyone
    taken_over_at: datetime | None = None
    visitor_seen_at: datetime | None = None  # the chat widget's last check-in
    created_at: datetime
    updated_at: datetime


class OwnerNotificationRead(BaseModel):
    """One owner SMS alert a conversation triggered, for the conversation page.

    Fields are optional for the same reason as ConversationSentimentRead: this
    comes out of the schemaless ``state_json`` column.
    """

    event: str | None = None  # escalation | lead | booking (NOTIFY_EVENTS)
    to: str | None = None  # owner's notification phone, as configured
    # send_sms result at send time: sent | skipped_no_creds | opted_out |
    # invalid_number | error. "sent" means Twilio accepted it, not delivered.
    # "no_phone" means no alert phone was set, so only the email fallback ran.
    status: str | None = None
    sid: str | None = None  # Twilio message SID, when accepted
    error: str | None = None
    sent_at: datetime | None = None
    # Set later by /api/v1/sms/status: Twilio MessageStatus once the carrier
    # reports back — delivered | undelivered | failed | sent | ... None until
    # a callback arrives (or if WEBHOOK_URL isn't configured).
    delivery_status: str | None = None
    delivery_error_code: str | None = None  # Twilio ErrorCode, e.g. "30044"
    delivery_status_at: datetime | None = None
    # Email fallback, when the text didn't reach the owner (escalations only).
    fallback_channel: str | None = None  # "email"
    fallback_to: list[str] = Field(default_factory=list)  # owner login emails it went to
    # sent | skipped_no_creds | no_recipient | error (app.services.email.EmailResult)
    fallback_status: str | None = None
    fallback_error: str | None = None
    fallback_at: datetime | None = None


class ConversationWithMessages(ConversationRead):
    system_prompt: str | None = None
    state_json: dict[str, Any] = Field(default_factory=dict)
    owner_notifications: list[OwnerNotificationRead] = Field(default_factory=list)
    messages: list[MessageRead] = Field(default_factory=list)


class ConversationUpdate(BaseModel):
    """Owner action on a conversation's escalation state.

    The only mutation an owner can make today is resolving an escalation —
    there is no way to *create* one from the dashboard, since escalation is
    always the agent's own judgment (handoff_to_human). A bogus value 422s
    via the Literal rather than silently no-op'ing.
    """

    escalation_status: Literal["needs_review", "handled"]


# ── Lead ─────────────────────────────────────────────────────────


class CustomerSummary(BaseModel):
    id: UUID
    name: str | None
    phone: str | None
    address: str | None


# Where a lead stands; see app.models.LEAD_STAGES.
LeadStage = Literal["new", "booked", "quoted", "completed", "lost"]
# Why a lead was lost; see app.models.LOST_REASONS.
LostReason = Literal[
    "price", "competitor", "estimate_only", "decided_not_to", "no_response", "out_of_scope", "other"
]


class LeadBase(BaseModel):
    stage: LeadStage = "new"
    source: str | None = None
    intake_json: dict[str, Any] = Field(default_factory=dict)
    conversation_summary: str | None = None
    score: int | None = None


class LeadCreate(LeadBase):
    customer_id: UUID | None = None
    service_id: UUID | None = None


class LeadRead(ORMSchema, LeadBase):
    id: UUID
    business_id: UUID
    customer_id: UUID | None
    customer: CustomerSummary | None = None
    service_id: UUID | None
    service_name: str | None = None
    conversation_summary_updated_at: datetime | None = None
    stage_changed_at: datetime | None = None  # when the stage last changed
    lost_reason: LostReason | None = None  # set when stage is "lost"
    lost_note: str | None = None  # the owner's optional note on a lost lead
    created_at: datetime


class LeadUpdate(BaseModel):
    """A change to a lead. Moving it to "lost" needs a lost_reason; moving it
    anywhere else clears the reason and note."""

    stage: LeadStage | None = None
    lost_reason: LostReason | None = None
    lost_note: str | None = None
    score: int | None = None
    intake_json: dict[str, Any] | None = None
    conversation_summary: str | None = None


# ── Service catalog & providers ─────────────────────────────────


class ServiceCatalogItemRead(ORMSchema):
    id: UUID
    business_id: UUID
    name: str
    duration_min: int
    price_range_min: float | None
    price_range_max: float | None
    # What the price covers when it isn't the whole cost; None = nothing to add.
    price_note: str | None = None
    intake_schema_json: dict[str, Any]
    # Skill tags a provider needs to be booked for this service; [] = anyone.
    required_skills_json: list[str] = Field(default_factory=list)


def _clean_skill_tags(skills: list[str]) -> list[str]:
    """Store skill tags in canonical form, de-duplicated, first-seen order.

    "Dry Eye", "dry_eye " and "dry eye" all become "dry_eye" (see
    normalize_skill_tag). Matching would treat them alike anyway; storing one
    form keeps the Settings pickers from showing the same skill twice.
    """
    cleaned: list[str] = []
    for skill in skills:
        tag = normalize_skill_tag(skill)
        if tag and tag not in cleaned:
            cleaned.append(tag)
    return cleaned


# A list of skill tags, cleaned on the way in (see _clean_skill_tags).
SkillTags = Annotated[list[str], AfterValidator(_clean_skill_tags)]


def _clean_price_note(note: str | None) -> str | None:
    """Put a price note on one line; a blank one becomes None (no note).

    One line because the note sits inside a bullet of the agent's instructions,
    where a line break would split the service list.
    """
    return " ".join(note.split()) or None if note else None


# What a service's price covers, cleaned on the way in. 200 = the column's size.
PriceNote = Annotated[
    Annotated[str, Field(max_length=200)] | None, AfterValidator(_clean_price_note)
]


class ServiceCatalogItemCreate(BaseModel):
    name: str
    duration_min: int = 60
    price_range_min: float | None = None
    price_range_max: float | None = None
    price_note: PriceNote = None
    # Skill tags a provider needs for this service; [] = anyone can do it.
    required_skills_json: SkillTags = Field(default_factory=list)


class ServiceCatalogItemUpdate(BaseModel):
    name: str | None = None
    duration_min: int | None = None
    price_range_min: float | None = None
    price_range_max: float | None = None
    price_note: PriceNote = None  # null or blank clears it
    # Replaces the whole list when sent; [] clears it (anyone can do it).
    required_skills_json: SkillTags | None = None


class ProviderRead(ORMSchema):
    id: UUID
    business_id: UUID
    name: str
    calendar_external_id: str | None
    skills_json: dict[str, Any]
    home_base_address: str | None


class ProviderAvailabilityRead(ORMSchema):
    id: UUID
    provider_id: UUID
    weekday: int
    start_time: time
    end_time: time


class AvailabilitySlotInput(BaseModel):
    weekday: int
    start_time: time
    end_time: time


class ProviderAvailabilityUpdate(BaseModel):
    slots: list[AvailabilitySlotInput]


class ProviderSkillsUpdate(BaseModel):
    """New full list of skill tags for a provider (replaces the old list)."""

    skills: SkillTags  # skill tags, e.g. ["dry_eye", "glaucoma"]; [] = none


class ProviderWithAvailability(ORMSchema):
    id: UUID
    business_id: UUID
    name: str
    # Skill tags this provider performs; services can require them.
    skills: list[str] = Field(default_factory=list)
    availability: list[ProviderAvailabilityRead] = Field(default_factory=list)


# ── Booking ──────────────────────────────────────────────────────


class BookingBase(BaseModel):
    start_time: datetime
    end_time: datetime
    status: Literal["scheduled", "completed", "cancelled", "no_show"] = "scheduled"


class BookingCreate(BookingBase):
    lead_id: UUID | None = None
    customer_id: UUID | None = None
    service_id: UUID | None = None
    provider_id: UUID | None = None


class BookingRead(ORMSchema, BookingBase):
    id: UUID
    business_id: UUID
    # IANA timezone (e.g. "America/Los_Angeles") for the owning business —
    # surfaced so the dashboard can render start/end/created/updated in the
    # business's local time regardless of where the dashboard server is
    # hosted (Vercel containers default to UTC, which was causing 9pm-instead-
    # of-2pm display bugs). Nullable in the schema for defensive reasons
    # (endpoint must selectinload(Booking.business) to populate this);
    # in practice every booking has a non-null business_id.
    business_timezone: str | None = None
    lead_id: UUID | None
    customer_id: UUID | None
    customer_name: str | None = None
    customer_phone: str | None = None
    customer_address: str | None = None
    service_id: UUID | None
    service_name: str | None = None
    provider_id: UUID | None
    provider_name: str | None = None
    external_system: str | None
    external_booking_id: str | None
    sync_status: str
    sync_error_reason: str | None = None
    meeting_url: str | None = None
    owner_approved_at: datetime | None
    # Set only on the response to a move or cancellation the owner made: what
    # happened to the text telling the customer. "sent", a send_sms status
    # such as "opted_out" or "skipped_no_creds", or "no_phone" / "in_past" /
    # "unchanged" (see app.services.booking_notifications). None otherwise.
    customer_text_status: str | None = None
    created_at: datetime
    updated_at: datetime


class BookingReschedule(BaseModel):
    start_time: datetime
    end_time: datetime
    reason: str | None = None


class BookingUpdate(BaseModel):
    status: Literal["scheduled", "completed", "cancelled", "no_show"] | None = None
    start_time: datetime | None = None
    end_time: datetime | None = None


class SlotRead(BaseModel):
    """Bookable availability slot returned by GET /availability."""

    start_time: datetime
    end_time: datetime
    provider_id: UUID
    provider_name: str


# ── Calendar view ────────────────────────────────────────────────


class CalendarGoogleEvent(BaseModel):
    """A read-only event from the owner's Google Calendar, shown beside bookings."""

    id: str  # Google's event id
    title: str  # event summary, or "Busy" when Google hides it
    start: datetime
    end: datetime  # exclusive
    all_day: bool
    busy: bool  # whether it blocks AI availability (free/declined events don't)
    html_link: str | None = None  # opens the event in Google Calendar


class CalendarGoogleSection(BaseModel):
    """Google Calendar's part of the calendar view, with how the read went.

    `status` tells the dashboard what to show: "not_connected" (no Google
    events, no banner), "ok" (`events` is the full list), or "error" (Google
    couldn't be read; `events` is empty and `error` says what to do), so a
    failed read never looks like a quiet calendar.
    """

    status: Literal["not_connected", "ok", "error"]
    events: list[CalendarGoogleEvent] = Field(default_factory=list)
    error: str | None = None  # owner-facing message when status == "error"


class CalendarRead(BaseModel):
    """Everything on the dashboard calendar for a date range (GET /calendar)."""

    timezone: str  # the business's IANA timezone; the range and grid are in it
    start: datetime  # range start: midnight of start_date in `timezone`, as UTC
    end: datetime  # range end (exclusive): midnight after end_date, as UTC
    bookings: list[BookingRead]  # non-cancelled bookings overlapping the range
    google: CalendarGoogleSection


# ── Follow-up ────────────────────────────────────────────────────


class FollowupRead(ORMSchema):
    id: UUID
    business_id: UUID
    lead_id: UUID | None
    booking_id: UUID | None
    trigger_type: str
    channel: Literal["sms", "email", "phone"]
    due_at: datetime
    status: Literal["pending", "approved", "sent", "dismissed", "failed"]
    message_template_id: str | None
    payload_json: dict[str, Any]
    sent_at: datetime | None


# ── Knowledge ────────────────────────────────────────────────────


class KnowledgeSourceCreate(BaseModel):
    source_type: Literal["pdf", "url", "text"]
    name: str
    source_uri: str | None = None
    content: str | None = None  # for "text" type


class KnowledgeSourceRead(ORMSchema):
    id: UUID
    business_id: UUID
    source_type: Literal["pdf", "url", "text"]
    name: str
    status: str  # pending | indexing | indexed | failed | crawling
    source_uri: str | None
    content: str | None = None
    chunk_count: int = 0
    crawl_mode: str = "exact"
    crawl_limit: int | None = None
    created_at: datetime


class DiscoveredUrl(BaseModel):
    url: str
    title: str


class CrawlBatchItem(BaseModel):
    url: str
    name: str


# ── Agents ───────────────────────────────────────────────────────


class AgentRead(ORMSchema):
    id: UUID
    business_id: UUID
    type: str
    instructions: str | None
    intake_instructions: str | None
    opening_message: str | None
    use_knowledge: bool
    tone: str
    voice_agent_enabled: bool
    created_at: datetime
    updated_at: datetime


class AgentUpdate(BaseModel):
    instructions: str | None = None
    intake_instructions: str | None = None
    opening_message: str | None = None
    tone: str | None = None
    voice_agent_enabled: bool | None = None
    use_knowledge: bool | None = None


class ChatConfigRead(BaseModel):
    opening_message: str


# ── Chat (public widget) ─────────────────────────────────────────


class ChatMessageRequest(BaseModel):
    business_id: str
    message: str
    conversation_id: str | None = None


class ChatMessageResponse(BaseModel):
    # The AI's reply; None while a person has taken over the chat (their
    # replies arrive through GET /chat/messages instead).
    reply: str | None
    conversation_id: str
    # Ids of every message this turn saved (the greeting on a first turn, the
    # customer's message, the reply), so the widget's polling won't show them twice.
    message_ids: list[str] = Field(default_factory=list)
    human: str | None = None  # who has taken over the chat, if anyone ("Tom")


class ChatPolledMessage(BaseModel):
    """One message the widget (or the person in the chat) hasn't shown yet."""

    id: str
    sender_type: str  # customer | ai | owner
    sender_name: str | None = None  # the person's name for "owner" messages
    body: str
    created_at: datetime


class ChatPollResponse(BaseModel):
    """New messages for a chat, and whether a person is in it."""

    messages: list[ChatPolledMessage]
    human: str | None  # who has taken over the chat ("Tom"), or None when the AI is answering
    # Pass back as `after` on the next check. Deliberately a little in the
    # past (takeover.POLL_OVERLAP), so expect some ids you already have.
    server_time: datetime


# ── Overview ─────────────────────────────────────────────────────


class ActivityItem(BaseModel):
    kind: Literal["booking", "lead", "recovery", "followup"]
    text: str
    occurred_at: datetime
    lead_id: UUID | None = None
    booking_id: UUID | None = None
    lead_stage: str | None = None


class OverviewResponse(BaseModel):
    # KPI cards
    total_leads: int
    leads_last_30d: int
    bookings_total: int
    bookings_last_30d: int
    bookings_future: int
    bookings_today: int
    recovered_revenue_total: int  # recovered leads × AVG_TICKET_USD
    recovered_revenue_30d: int
    # Needs attention (shown only when > 0)
    followups_overdue: int
    sync_errors: int
    bookings_from_recovery_today: int
    quotes_waiting: int  # leads quoted 2+ days ago with no answer
    jobs_completed_30d: int  # leads the owner marked Completed in the last 30 days
    recent_activity: list[ActivityItem]


# ── Generic ──────────────────────────────────────────────────────


class Health(BaseModel):
    status: Literal["ok", "degraded"] = "ok"
    db: Literal["ok", "error"] = "ok"
    env: str
    version: str


__all__ = [
    "ActivityItem",
    "AgentRead",
    "AgentUpdate",
    "BookingCreate",
    "ChatConfigRead",
    "ChatMessageRequest",
    "ChatMessageResponse",
    "BookingRead",
    "BookingReschedule",
    "BookingUpdate",
    "BusinessCreate",
    "BusinessRead",
    "BusinessUpdate",
    "ConversationRead",
    "ConversationWithMessages",
    "CustomerCreate",
    "CustomerRead",
    "CustomerSummary",
    "FollowupRead",
    "Health",
    "CrawlBatchItem",
    "DiscoveredUrl",
    "KnowledgeSourceCreate",
    "IntegrationOut",
    "KnowledgeSourceRead",
    "LeadCreate",
    "LeadRead",
    "LeadUpdate",
    "MeRead",
    "MessageCreate",
    "MessageRead",
    "OverviewResponse",
    "PaginatedBusinesses",
    "AvailabilitySlotInput",
    "ProviderAvailabilityRead",
    "ProviderAvailabilityUpdate",
    "ProviderRead",
    "ProviderWithAvailability",
    "ServiceCatalogItemCreate",
    "ServiceCatalogItemRead",
    "ServiceCatalogItemUpdate",
    "SlotRead",
    "UserInviteRequest",
    "UserInviteResponse",
    "UserRead",
]


# ── Integrations ─────────────────────────────────────────────────


class IntegrationOut(ORMSchema):
    id: UUID
    provider: str
    calendar_id: str | None
    created_at: datetime


# ── Alert list (Settings → Team & alerts) ───────────────────────


class AlertRecipientRead(BaseModel):
    """One person on the business's alert list, as Settings shows it."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    position: int  # order on the list, 0 first; live transfers ring in this order
    name: str
    phone: str | None  # E.164
    email: str | None
    sms_enabled: bool
    email_enabled: bool
    takes_live_calls: bool
    sms_consent: str  # pending | granted | declined (replied STOP)
    sms_consent_at: datetime | None
    consent_requested_at: datetime | None  # when the last "Reply YES" text went out


class AlertRecipientWrite(BaseModel):
    """Create or replace one person on the alert list. Validated in the endpoint."""

    name: str = Field(min_length=1, max_length=120)
    phone: str | None = None  # any format; normalized to E.164
    email: str | None = None
    sms_enabled: bool = True
    email_enabled: bool = False
    takes_live_calls: bool = False


class AlertRecipientOrder(BaseModel):
    """The whole list's ids in their new order (every id exactly once)."""

    ids: list[UUID]


class EmergencyRuleItem(BaseModel):
    """One emergency situation and its fixed safety words (app.agents.emergency.EmergencyRule)."""

    symptom: str = Field(min_length=1, max_length=300)
    safety: str | None = Field(default=None, max_length=600)


class EmergencyRulesRead(BaseModel):
    """What the agent treats as an emergency here, for Settings."""

    universal: list[EmergencyRuleItem]  # always on, not editable (e.g. "someone is in danger")
    rules: list[EmergencyRuleItem]  # this business's rules after the universal ones
    is_default: bool  # True when `rules` are the vertical's defaults, not the owner's own list


class EmergencyRulesWrite(BaseModel):
    """The owner's own list (replaces the vertical defaults); null goes back to the defaults."""

    rules: list[EmergencyRuleItem] | None = Field(default=None, max_length=30)


# ── Claim page (public, token-authorized) ───────────────────────


class ClaimMessage(BaseModel):
    """One recent message, so the claimer knows what the customer said."""

    sender_type: str  # customer | ai | owner
    body: str
    created_at: datetime | None


class ClaimView(BaseModel):
    """What the claim page shows. Customer details only while the escalation is open."""

    business_name: str
    # open: nobody has it | claimed: someone has it | closed: handled, or the link expired
    status: Literal["open", "claimed", "closed"]
    you: str  # the name this link was sent to ("Tom")
    claimed_by: str | None = None
    claimed_by_you: bool = False
    customer_name: str | None = None
    customer_phone: str | None = None  # E.164, for the "Call" button
    reason: str | None = None
    emergency: bool = False
    channel: str | None = None  # phone | chat
    recent_messages: list[ClaimMessage] = Field(default_factory=list)
    inbox_url: str | None = None  # the conversation in the dashboard (needs a login)
    # Web chat takeover (Phase 2b):
    customer_in_chat: bool = False  # the customer's chat widget checked in within the last 30s
    taken_over_by: str | None = None  # who is in the chat with the customer, if anyone
    in_chat_you: bool = False  # this link's person is the one in the chat


class ClaimResponse(ClaimView):
    """The page after "I'll take it": the view plus what happened."""

    # claimed | already_yours | taken | closed (app.services.claims.ClaimResult)
    result: str


class ClaimReply(BaseModel):
    """A reply typed into the claim page's chat."""

    body: str = Field(min_length=1, max_length=2000)



class ChatReplyCreate(BaseModel):
    """A reply typed into the Inbox's chat box."""

    body: str = Field(min_length=1, max_length=2000)


class LiveTransferSetting(BaseModel):
    """When the AI may ring the team live during a call (app.models.LIVE_TRANSFER_MODES, LIVE_TRANSFER_PERSON_MODES)."""

    # For a confirmed emergency.
    mode: Literal["off", "after_hours", "always"]
    # For a caller who asks to talk to a person. On a PUT, None (or left
    # out) keeps the current value; responses always fill it in.
    person_mode: Literal["off", "after_hours"] | None = None
    # How many people would be rung right now (takes live calls, a usable phone).
    people: int = 0
