"""Contacts: the people a business's front office has dealt with.

A contact is a `Customer` row (no separate table). This module derives what
the Contacts page shows about each one, in SQL so the list can filter, count
and sort without loading every row:

- **stage**: how far their most recent request got (Contacted, Lead, Booked,
  ...), see docs/plans/contacts-and-campaigns.md "What a contact is".
- **is_customer**: whether they've ever had work completed (the Customer badge).
- **last_contact_at / last_job_at**: for sorting and "who haven't we seen".

It also holds the edit-history writer (`record_contact_edits`), shared by the
dashboard and the AI's `update_customer_contact` tool so both land in one
history, and contact deletion.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import structlog
from sqlalchemy import ColumnElement, Select, and_, case, delete, exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    CONTACT_EDITABLE_FIELDS,
    CONTACT_EDITORS,
    NON_CONTACT_CALLER_TYPES,
    Booking,
    ContactEdit,
    Conversation,
    Customer,
    Followup,
    Lead,
    ServiceCatalogItem,
)

log = structlog.get_logger()

# The stages a contact can be in, in the order the page shows its filter chips.
CONTACT_STAGES: tuple[str, ...] = ("contacted", "lead", "booked", "quoted", "completed", "lost")

# Lead.stage values that mean "asked for service, nothing scheduled yet".
OPEN_LEAD_STAGES: tuple[str, ...] = ("new", "qualified")

# How long a quote can wait for an answer before it shows under "Quotes waiting"
# (ServiceTitan's playbook follows up unsold estimates after 48 hours).
QUOTE_FOLLOW_UP_AFTER = timedelta(days=2)

# Sort orders the list accepts, keyed by the `sort` query value.
CONTACT_SORTS: tuple[str, ...] = ("last_contact", "last_job", "name")


class ContactDeleteBlockedError(Exception):
    """Raised when a contact can't be deleted because they have an upcoming booking."""


def _latest_lead_column(column: Any) -> Any:
    """Scalar subquery: `column` of the contact's most recent lead, or NULL if none.

    `correlate(Customer)` ties it to the outer contact row even when it's nested
    inside another subquery (e.g. "bookings on the latest lead"). Without it,
    SQLAlchemy only auto-correlates to the directly enclosing SELECT, which has
    no `customers`, so it added its own and read the newest lead of *any*
    contact: a contact's cancelled or completed bookings were judged against
    someone else's lead.
    """
    return (
        select(column)
        .where(Lead.customer_id == Customer.id)
        .order_by(Lead.created_at.desc())
        .limit(1)
        .correlate(Customer)
        .scalar_subquery()
    )


def _latest_lead_service() -> Any:
    """Scalar subquery: the service name on the contact's most recent lead, or NULL."""
    return (
        select(ServiceCatalogItem.name)
        .join(Lead, Lead.service_id == ServiceCatalogItem.id)
        .where(Lead.customer_id == Customer.id)
        .order_by(Lead.created_at.desc())
        .limit(1)
        .scalar_subquery()
    )


def _stage_expression() -> ColumnElement[str | None]:
    """The contact's stage as a SQL CASE, NULL for someone with no conversation or lead.

    A contact's stage comes from their most recent lead, read together with
    that lead's bookings, in this order:
    1. Completed: the owner marked it Completed, or one of its bookings was completed.
    2. Lost / Quoted: the owner's tap.
    3. Booked, unless every booking it had was cancelled or a no-show: then
       it's back to Lead. Cancellations happen in several places (the AI, the
       dashboard, Google Calendar), so this is derived rather than written back.
    4. Lead: new or qualified.
    5. Contacted: conversations but never a lead.
    Someone with neither (e.g. an imported or older record) has no stage.
    """
    latest_stage = _latest_lead_column(Lead.stage)
    latest_lead_id = _latest_lead_column(Lead.id)
    has_conversation = exists().where(Conversation.customer_id == Customer.id)
    latest_has_completed_booking = exists().where(
        Booking.lead_id == latest_lead_id, Booking.status == "completed"
    )
    latest_has_bookings = exists().where(Booking.lead_id == latest_lead_id)
    latest_has_live_booking = exists().where(
        Booking.lead_id == latest_lead_id, Booking.status.in_(("scheduled", "completed"))
    )
    return case(
        (or_(latest_stage == "completed", latest_has_completed_booking), "completed"),
        (latest_stage == "lost", "lost"),
        (latest_stage == "quoted", "quoted"),
        (and_(latest_stage == "booked", latest_has_bookings, ~latest_has_live_booking), "lead"),
        (latest_stage == "booked", "booked"),
        (latest_stage.in_(OPEN_LEAD_STAGES), "lead"),
        (has_conversation, "contacted"),
        else_=None,
    )


def _is_customer_expression() -> ColumnElement[bool]:
    """True for the Customer badge: work completed (a booking or a lead marked
    Completed), they told the AI they're a past customer, or the owner's
    import said so."""
    return or_(
        Customer.is_past_customer.is_(True),
        exists().where(Booking.customer_id == Customer.id, Booking.status == "completed"),
        exists().where(Lead.customer_id == Customer.id, Lead.stage == "completed"),
        exists().where(
            Conversation.customer_id == Customer.id,
            Conversation.caller_type == "existing_customer",
        ),
    )


def _is_filtered_expression() -> ColumnElement[bool]:
    """True when the contact isn't a real contact: hidden from the list, shown under Filtered.

    Hidden only when every one of their conversations was classified as a
    non-contact type (spam, vendor, wrong number, job seeker). An
    unclassified or "unsure" conversation, any lead, or a team member's
    "this is a real contact" keeps them visible: it's better to show a
    questionable caller than to hide a real customer.
    """
    return and_(
        Customer.confirmed_real_at.is_(None),
        ~exists().where(Lead.customer_id == Customer.id),
        exists().where(
            Conversation.customer_id == Customer.id,
            Conversation.caller_type.in_(NON_CONTACT_CALLER_TYPES),
        ),
        ~exists().where(
            Conversation.customer_id == Customer.id,
            or_(
                Conversation.caller_type.is_(None),
                Conversation.caller_type.not_in(NON_CONTACT_CALLER_TYPES),
            ),
        ),
    )


def _latest_of(first: Any, second: Any) -> Any:
    """SQL for the later of two nullable timestamps (NULL only when both are)."""
    return case(
        (first.is_(None), second),
        (second.is_(None), first),
        (first >= second, first),
        else_=second,
    )


def contacts_subquery(business_id: UUID, search: str | None = None) -> Any:
    """One row per contact of `business_id`, with the derived columns the list uses.

    Args:
        business_id: The tenant. Every row is filtered to it (tenant isolation).
        search: Optional text to match against name, email, or phone digits,
            case-insensitively. Blank means no search.

    Returns:
        A SQLAlchemy subquery with columns id, name, phone, email, address,
        created_at, source, stage, stage_changed_at (when their latest lead's stage
        last changed), lost_reason (their latest lead's, when Lost),
        is_customer, is_filtered, last_contact_at, last_job_at, latest_service,
        oldest_open_visit_end (end of the earliest scheduled visit on their
        latest lead; NULL when none).
    """
    last_contact_at = (
        select(func.max(Conversation.created_at))
        .where(Conversation.customer_id == Customer.id)
        .scalar_subquery()
    )
    # Last job: the latest of their last completed booking, the last lead the
    # owner marked Completed (most jobs never touch our calendar), and the last
    # service date from the owner's imported list.
    last_completed_booking = (
        select(func.max(Booking.start_time))
        .where(Booking.customer_id == Customer.id, Booking.status == "completed")
        .scalar_subquery()
    )
    last_completed_lead = (
        select(func.max(Lead.stage_changed_at))
        .where(Lead.customer_id == Customer.id, Lead.stage == "completed")
        .scalar_subquery()
    )
    last_job_at = _latest_of(
        _latest_of(last_completed_booking, last_completed_lead), Customer.last_service_at
    )
    # The end of the earliest still-"scheduled" visit on their latest lead: once
    # that's in the past, the visit happened (or didn't) and nobody has said
    # which, so it belongs on the "Past appointments" follow-up list.
    oldest_open_visit_end = (
        select(func.min(Booking.end_time))
        .where(Booking.lead_id == _latest_lead_column(Lead.id), Booking.status == "scheduled")
        .scalar_subquery()
    )
    stmt: Select[Any] = select(
        Customer.id,
        Customer.name,
        Customer.phone,
        Customer.email,
        Customer.address,
        Customer.created_at,
        Customer.source,
        _stage_expression().label("stage"),
        _latest_lead_column(Lead.stage_changed_at).label("stage_changed_at"),
        _latest_lead_column(Lead.lost_reason).label("lost_reason"),
        _is_customer_expression().label("is_customer"),
        _is_filtered_expression().label("is_filtered"),
        last_contact_at.label("last_contact_at"),
        last_job_at.label("last_job_at"),
        _latest_lead_service().label("latest_service"),
        oldest_open_visit_end.label("oldest_open_visit_end"),
    ).where(Customer.business_id == business_id)

    term = (search or "").strip().lower()
    if term:
        like = f"%{term}%"
        conditions = [func.lower(Customer.name).like(like), func.lower(Customer.email).like(like)]
        # Phones are stored as E.164 (+14255550100); match on digits so
        # "425-555" and "(425) 555" both find it.
        digits = "".join(ch for ch in term if ch.isdigit())
        if len(digits) >= 3:
            conditions.append(Customer.phone.like(f"%{digits}%"))
        stmt = stmt.where(or_(*conditions))
    return stmt.subquery("contacts")


def _is_quote_waiting(contacts: Any, now: datetime | None) -> ColumnElement[bool]:
    """SQL: the contact's latest lead has been Quoted for over QUOTE_FOLLOW_UP_AFTER."""
    waiting_since = (now or datetime.now(UTC)) - QUOTE_FOLLOW_UP_AFTER
    return and_(
        contacts.c.stage == "quoted",
        or_(contacts.c.stage_changed_at.is_(None), contacts.c.stage_changed_at < waiting_since),
    )


def _is_past_appointment(contacts: Any, now: datetime | None) -> ColumnElement[bool]:
    """SQL: the contact is Booked but a scheduled visit's end time has passed with no outcome.

    Nothing marks a visit done on its own, so without this list a finished job
    stays "Booked" forever and Completed / Last job never fill in. An owner's
    Booked tap with no calendar booking has no visit time, so it never shows.
    """
    return and_(
        contacts.c.stage == "booked",
        contacts.c.oldest_open_visit_end < (now or datetime.now(UTC)),
    )


def _matching_contacts(
    contacts: Any,
    *,
    stage: str | None,
    customers_only: bool,
    filtered: bool,
    quote_waiting: bool,
    past_appointment: bool,
    now: datetime | None,
) -> Select[Any]:
    """Select the rows of `contacts` (a contacts_subquery) that the page's filters keep.

    Shared by the list and the CSV export so an export holds exactly the
    contacts the owner was looking at. Arguments mean what they do on
    list_contacts.
    """
    matching = select(contacts).where(
        contacts.c.is_filtered if filtered else ~contacts.c.is_filtered
    )
    if stage is not None:
        matching = matching.where(contacts.c.stage == stage)
    if customers_only:
        matching = matching.where(contacts.c.is_customer)
    if quote_waiting:
        matching = matching.where(_is_quote_waiting(contacts, now))
    if past_appointment:
        matching = matching.where(_is_past_appointment(contacts, now))
    return matching


def _contact_order(contacts: Any, sort: str) -> list[Any]:
    """ORDER BY terms for a CONTACT_SORTS value; ties go to the newest contact."""
    if sort == "name":
        return [func.lower(contacts.c.name).asc().nulls_last(), contacts.c.created_at.desc()]
    if sort == "last_job":
        return [contacts.c.last_job_at.desc().nulls_last(), contacts.c.created_at.desc()]
    return [contacts.c.last_contact_at.desc().nulls_last(), contacts.c.created_at.desc()]


@dataclass(frozen=True)
class ContactListResult:
    """One page of the contact list plus the counts behind the filter chips."""

    rows: list[dict[str, Any]]  # each row: the contacts_subquery columns, by name
    total: int  # contacts matching the current stage/customer filters
    stage_counts: dict[str, int]  # stage -> contacts in it, ignoring the stage filter
    customer_count: int  # contacts with the Customer badge, ignoring the filters
    all_count: int  # every visible contact matching the search
    filtered_count: int  # contacts hidden as spam, vendors, wrong numbers, job seekers
    quote_waiting_count: int  # visible contacts quoted 2+ days ago with no answer
    past_appointment_count: int  # visible Booked contacts whose visit passed with no outcome


async def list_contacts(
    db: AsyncSession,
    business_id: UUID,
    *,
    search: str | None = None,
    stage: str | None = None,
    customers_only: bool = False,
    filtered: bool = False,
    quote_waiting: bool = False,
    past_appointment: bool = False,
    sort: str = "last_contact",
    limit: int = 50,
    offset: int = 0,
    now: datetime | None = None,
) -> ContactListResult:
    """List a business's contacts for the Contacts page.

    Args:
        db: The request's session.
        business_id: The tenant; only its contacts are returned.
        search: Free text matched against name, email and phone.
        stage: One of CONTACT_STAGES to filter on, or None for all.
        customers_only: Only contacts with the Customer badge.
        filtered: Show the hidden contacts (spam, vendors, ...) instead of the
            visible ones. The stage and customer filters still apply.
        quote_waiting: Only contacts whose latest lead has been Quoted for
            longer than QUOTE_FOLLOW_UP_AFTER with no answer: the follow-up list.
        past_appointment: Only Booked contacts whose scheduled visit has ended
            with no outcome recorded (the "what happened?" list).
        sort: One of CONTACT_SORTS. "last_contact" and "last_job" are newest
            first with never-contacted / no-job contacts last; "name" is A-Z.
        limit: Page size (the endpoint caps it).
        offset: Rows to skip, for paging.
        now: The current time (tests pass a fixed one), for quote_waiting
            and past_appointment.

    Returns:
        ContactListResult. Chip counts ignore the stage filter, so every chip
        keeps its number while one is selected; they count visible contacts
        only, plus filtered_count for the Filtered chip.

    Raises:
        ValueError: `stage` or `sort` isn't a known value.
    """
    if stage is not None and stage not in CONTACT_STAGES:
        raise ValueError(f"unknown stage {stage!r}")
    if sort not in CONTACT_SORTS:
        raise ValueError(f"unknown sort {sort!r}")

    contacts = contacts_subquery(business_id, search)

    visible = ~contacts.c.is_filtered
    counts_rows = (
        await db.execute(
            select(contacts.c.stage, func.count()).where(visible).group_by(contacts.c.stage)
        )
    ).all()
    stage_counts = {name: 0 for name in CONTACT_STAGES}
    all_count = 0
    for stage_name, count in counts_rows:
        all_count += count
        if stage_name in stage_counts:
            stage_counts[stage_name] = count
    customer_count = (
        await db.execute(select(func.count()).where(contacts.c.is_customer, visible))
    ).scalar_one()
    filtered_count = (
        await db.execute(select(func.count()).where(contacts.c.is_filtered))
    ).scalar_one()
    quote_waiting_count = (
        await db.execute(select(func.count()).where(visible, _is_quote_waiting(contacts, now)))
    ).scalar_one()
    past_appointment_count = (
        await db.execute(select(func.count()).where(visible, _is_past_appointment(contacts, now)))
    ).scalar_one()

    matching = _matching_contacts(
        contacts,
        stage=stage,
        customers_only=customers_only,
        filtered=filtered,
        quote_waiting=quote_waiting,
        past_appointment=past_appointment,
        now=now,
    )
    total = (await db.execute(select(func.count()).select_from(matching.subquery()))).scalar_one()

    ordered = matching.order_by(*_contact_order(contacts, sort))
    page = (await db.execute(ordered.limit(limit).offset(offset))).mappings()
    return ContactListResult(
        rows=[dict(row) for row in page],
        total=total,
        stage_counts=stage_counts,
        customer_count=customer_count,
        all_count=all_count,
        filtered_count=filtered_count,
        quote_waiting_count=quote_waiting_count,
        past_appointment_count=past_appointment_count,
    )


async def contacts_for_export(
    db: AsyncSession,
    business_id: UUID,
    *,
    search: str | None = None,
    stage: str | None = None,
    customers_only: bool = False,
    filtered: bool = False,
    quote_waiting: bool = False,
    past_appointment: bool = False,
    sort: str = "last_contact",
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Every contact the Contacts page would list with these filters, unpaged, for the CSV export.

    Arguments mean what they do on list_contacts; the rows have the
    contacts_subquery columns.

    Raises:
        ValueError: `stage` or `sort` isn't a known value.
    """
    if stage is not None and stage not in CONTACT_STAGES:
        raise ValueError(f"unknown stage {stage!r}")
    if sort not in CONTACT_SORTS:
        raise ValueError(f"unknown sort {sort!r}")
    contacts = contacts_subquery(business_id, search)
    matching = _matching_contacts(
        contacts,
        stage=stage,
        customers_only=customers_only,
        filtered=filtered,
        quote_waiting=quote_waiting,
        past_appointment=past_appointment,
        now=now,
    )
    result = await db.execute(matching.order_by(*_contact_order(contacts, sort)))
    return [dict(row) for row in result.mappings()]


async def get_contact_row(
    db: AsyncSession, business_id: UUID, contact_id: UUID
) -> dict[str, Any] | None:
    """The derived row for one contact, or None if it isn't this business's."""
    contacts = contacts_subquery(business_id)
    row = (
        (await db.execute(select(contacts).where(contacts.c.id == contact_id)))
        .mappings()
        .one_or_none()
    )
    return dict(row) if row is not None else None


@dataclass(frozen=True)
class Editor:
    """Who is making a contact edit, for the edit history."""

    kind: str  # one of CONTACT_EDITORS
    user_id: UUID | None = None  # the signed-in user, for "owner" edits
    email: str | None = None  # that user's email, kept so history reads after they leave


AI_EDITOR = Editor(kind="ai")


async def record_contact_edits(
    db: AsyncSession,
    customer: Customer,
    changes: dict[str, tuple[str | None, str | None]],
    editor: Editor,
) -> None:
    """Write one ContactEdit row per changed field.

    Args:
        db: The session; rows are added, not committed.
        customer: The contact that changed.
        changes: field name (one of CONTACT_EDITABLE_FIELDS) -> (old value,
            new value). Fields whose value didn't actually change are skipped.
        editor: Who made the change.

    Raises:
        ValueError: an unknown field name or editor kind (a programming error).
    """
    if editor.kind not in CONTACT_EDITORS:
        raise ValueError(f"unknown editor {editor.kind!r}")
    for field_name, (old_value, new_value) in changes.items():
        if field_name not in CONTACT_EDITABLE_FIELDS:
            raise ValueError(f"unknown contact field {field_name!r}")
        if old_value == new_value:
            continue
        db.add(
            ContactEdit(
                business_id=customer.business_id,
                customer_id=customer.id,
                edited_by=editor.kind,
                edited_by_user_id=editor.user_id,
                edited_by_email=editor.email,
                field=field_name,
                old_value=old_value,
                new_value=new_value,
            )
        )
    await db.flush()


async def delete_contact(db: AsyncSession, customer: Customer, now: datetime | None = None) -> None:
    """Delete a contact and everything about them: conversations, leads, bookings, follow-ups.

    For "please delete my information" requests. SMS opt-outs (keyed on the
    phone number) and any other opt-out ledgers aren't tied to the contact, so
    they survive and the person is never contacted again by mistake.

    Args:
        db: The session; deletes are flushed, not committed.
        customer: The contact to delete (already checked to be the caller's tenant).
        now: The current time (tests pass a fixed one); defaults to now in UTC.

    Raises:
        ContactDeleteBlockedError: they have a scheduled booking that hasn't
            started yet. The owner cancels it first, so a technician isn't
            sent to a job that vanished and no calendar event is left behind.
    """
    now = now or datetime.now(UTC)
    upcoming = (
        await db.execute(
            select(Booking.id).where(
                Booking.customer_id == customer.id,
                Booking.status == "scheduled",
                Booking.start_time > now,
            )
        )
    ).first()
    if upcoming is not None:
        raise ContactDeleteBlockedError("contact has an upcoming booking")

    lead_ids = select(Lead.id).where(Lead.customer_id == customer.id)
    booking_ids = select(Booking.id).where(Booking.customer_id == customer.id)
    # Queued follow-ups first, or a reminder could still go out to the deleted person.
    await db.execute(
        delete(Followup).where(
            or_(Followup.lead_id.in_(lead_ids), Followup.booking_id.in_(booking_ids))
        )
    )
    # Messages, escalation claim links and delivery receipts cascade from conversations.
    await db.execute(delete(Conversation).where(Conversation.customer_id == customer.id))
    await db.execute(delete(Booking).where(Booking.customer_id == customer.id))
    await db.execute(delete(Lead).where(Lead.customer_id == customer.id))
    business_id = customer.business_id
    customer_id = customer.id
    await db.delete(customer)
    await db.flush()
    # No name or number in the log: the person asked to be forgotten.
    log.info("contacts.deleted", business_id=str(business_id), customer_id=str(customer_id))


# The fields an owner picks between when merging two contacts.
MERGE_FIELDS: tuple[str, ...] = ("name", "phone", "email", "address")


class ContactMergeError(ValueError):
    """Two contacts that can't be merged (the same one, or another business's)."""


async def merge_contacts(
    db: AsyncSession,
    keep: Customer,
    merge_in: Customer,
    take_from_other: set[str],
    editor: Editor,
) -> None:
    """Fold `merge_in` into `keep`, then delete `merge_in`.

    For duplicates the import's matching couldn't catch (a call from one
    number, a chat with another). The owner picks each field's value side by
    side rather than "newest wins". Everything about `merge_in` moves to
    `keep`: conversations, leads, bookings and edit history. Flags carry over
    if either had them (confirmed real, past customer, latest service date).
    The phone that isn't kept stops matching future calls (the page says so);
    SMS opt-outs are keyed on numbers, so none is lost.

    Args:
        db: The session; flushed, not committed.
        keep: The contact that stays (already checked to be the caller's tenant).
        merge_in: The contact folded in and deleted.
        take_from_other: Fields (from MERGE_FIELDS) whose value comes from
            `merge_in`; every other field keeps `keep`'s value, except that an
            empty field on `keep` takes `merge_in`'s value.
        editor: Who merged (recorded in the edit history for changed fields).

    Raises:
        ContactMergeError: the same contact twice, or two different businesses.
    """
    if keep.id == merge_in.id:
        raise ContactMergeError("Pick a different contact to merge with.")
    if keep.business_id != merge_in.business_id:
        raise ContactMergeError("Contact not found.")
    changes: dict[str, tuple[str | None, str | None]] = {}
    for field_name in MERGE_FIELDS:
        current = getattr(keep, field_name)
        other = getattr(merge_in, field_name)
        new_value = other if (field_name in take_from_other or not current) and other else current
        if new_value != current:
            changes[field_name] = (current, new_value)

    for model in (Conversation, Lead, Booking, ContactEdit):
        await db.execute(
            update(model)
            .where(model.customer_id == merge_in.id)
            .values(customer_id=keep.id)
            .execution_options(synchronize_session=False)
        )
    keep.confirmed_real_at = keep.confirmed_real_at or merge_in.confirmed_real_at
    keep.is_past_customer = keep.is_past_customer or merge_in.is_past_customer
    if merge_in.last_service_at and (
        keep.last_service_at is None or merge_in.last_service_at > keep.last_service_at
    ):
        keep.last_service_at = merge_in.last_service_at
    merged_id = merge_in.id
    await db.delete(merge_in)
    await db.flush()
    # Set after the other contact is gone, so a phone or email moving across
    # never exists on two contacts at once.
    for field_name, (_old, new_value) in changes.items():
        setattr(keep, field_name, new_value)
    if changes:
        await record_contact_edits(db, keep, changes, editor)
    await db.flush()
    log.info("contacts.merged", customer_id=str(keep.id), merged_id=str(merged_id))
