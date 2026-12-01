"""Contact endpoints: the Contacts page (docs/plans/contacts-and-campaigns.md, M1).

- GET    /contacts         list with search, stage filter, chip counts, sorting
- GET    /contacts/export  owner downloads the filtered list as a CSV file
- GET    /contacts/{id}    one contact with conversations, leads, bookings, edit history
- PATCH  /contacts/{id}    owner or staff fixes name, phone, email, address
- DELETE /contacts/{id}    owner deletes the contact and everything about them
- POST   /contacts/{id}/confirm-real   "this is a real contact": un-hides
  someone the caller-type filter hid
- POST   /contacts/{id}/merge   owner folds a duplicate into this contact
- POST   /contacts/import/preview   owner uploads a CSV: what importing would do
- POST   /contacts/import           owner confirms: the import runs

Every query is scoped to the signed-in user's business; another business's
contact id answers 404, the same as one that doesn't exist.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID
from zoneinfo import ZoneInfo

import structlog
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.tools.phone import normalize_phone
from app.core.auth import AuthUser, get_current_user, require_owner
from app.core.database import get_db
from app.models import (
    Booking,
    Business,
    ContactEdit,
    ContactImport,
    Conversation,
    Customer,
    EmailUnsubscribe,
    Lead,
    Message,
    ServiceCatalogItem,
)
from app.schemas import (
    ContactBookingRead,
    ContactConversationRead,
    ContactDetailRead,
    ContactEditRead,
    ContactImportRead,
    ContactLeadRead,
    ContactListRead,
    ContactMergeRequest,
    ContactRow,
    ContactUpdate,
    ImportPreviewRead,
    ImportRowRead,
)
from app.services.contact_export import build_contacts_csv
from app.services.contact_import import (
    IMPORT_CONFIRMATION,
    MAX_IMPORT_BYTES,
    PREVIEW_EXAMPLES,
    ImportFileError,
    ImportRow,
    ParsedFile,
    apply_import,
    guess_mapping,
    parse_csv,
    plan_import,
    validate_mapping,
)
from app.services.contacts import (
    CONTACT_SORTS,
    CONTACT_STAGES,
    ContactDeleteBlockedError,
    ContactMergeError,
    Editor,
    contacts_for_export,
    delete_contact,
    get_contact_row,
    list_contacts,
    merge_contacts,
    record_contact_edits,
)

router = APIRouter()
log = structlog.get_logger("avansa.contacts")

# Largest page the list returns, so one request can't pull a whole big list.
MAX_PAGE_SIZE = 200
DEFAULT_PAGE_SIZE = 50


@router.get("", response_model=ContactListRead)
async def list_contacts_endpoint(
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    q: str | None = None,
    stage: str | None = None,
    customers_only: bool = False,
    filtered: bool = False,
    quote_waiting: bool = False,
    past_appointment: bool = False,
    sort: str = "last_contact",
    limit: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    offset: int = Query(0, ge=0),
) -> ContactListRead:
    """List the business's contacts.

    Query params: `q` searches name, email and phone; `stage` is one of
    contacted | lead | booked; `customers_only` keeps only contacts with the
    Customer badge; `filtered` lists the hidden contacts (spam, vendors,
    wrong numbers, job seekers) instead; `quote_waiting` keeps only contacts
    quoted 2+ days ago with no answer (the follow-up list); `past_appointment`
    keeps only Booked contacts whose visit ended with no outcome recorded;
    `sort` is last_contact (default) |
    last_job | name.

    Raises:
        HTTPException 422: an unknown stage or sort value.
    """
    if stage is not None and stage not in CONTACT_STAGES:
        raise HTTPException(
            status_code=422, detail=f"stage must be one of {', '.join(CONTACT_STAGES)}"
        )
    if sort not in CONTACT_SORTS:
        raise HTTPException(
            status_code=422, detail=f"sort must be one of {', '.join(CONTACT_SORTS)}"
        )
    result = await list_contacts(
        db,
        user.business_id,
        search=q,
        stage=stage,
        customers_only=customers_only,
        filtered=filtered,
        quote_waiting=quote_waiting,
        past_appointment=past_appointment,
        sort=sort,
        limit=limit,
        offset=offset,
    )
    return ContactListRead(
        contacts=[ContactRow(**row) for row in result.rows],
        total=result.total,
        all_count=result.all_count,
        customer_count=result.customer_count,
        stage_counts=result.stage_counts,
        filtered_count=result.filtered_count,
        quote_waiting_count=result.quote_waiting_count,
        past_appointment_count=result.past_appointment_count,
    )


@router.get(
    "/export",
    response_class=Response,
    responses={200: {"content": {"text/csv": {}}, "description": "The contacts as a CSV file"}},
)
async def export_contacts_endpoint(
    user: AuthUser = Depends(require_owner),
    db: AsyncSession = Depends(get_db),
    q: str | None = None,
    stage: str | None = None,
    customers_only: bool = False,
    filtered: bool = False,
    quote_waiting: bool = False,
    past_appointment: bool = False,
    sort: str = "last_contact",
) -> Response:
    """Download the contacts the list shows with these filters, every page, as a CSV file.

    Takes the list's query params (`q`, `stage`, `customers_only`,
    `filtered`, `quote_waiting`, `past_appointment`, `sort`). Owner-only, like import: the whole
    customer list is the business's most valuable data, and a staff member
    leaving with it is the case to prevent. Each export is logged with who
    ran it and how many contacts it held.

    Raises:
        HTTPException 403: not an owner (from require_owner).
        HTTPException 422: an unknown stage or sort value.
    """
    if stage is not None and stage not in CONTACT_STAGES:
        raise HTTPException(
            status_code=422, detail=f"stage must be one of {', '.join(CONTACT_STAGES)}"
        )
    if sort not in CONTACT_SORTS:
        raise HTTPException(
            status_code=422, detail=f"sort must be one of {', '.join(CONTACT_SORTS)}"
        )
    business = await db.get(Business, user.business_id)
    if business is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Business not found")
    rows = await contacts_for_export(
        db,
        user.business_id,
        search=q,
        stage=stage,
        customers_only=customers_only,
        filtered=filtered,
        quote_waiting=quote_waiting,
        past_appointment=past_appointment,
        sort=sort,
    )
    unsubscribed = set(
        (
            await db.execute(
                select(EmailUnsubscribe.email).where(
                    EmailUnsubscribe.business_id == user.business_id
                )
            )
        ).scalars()
    )
    body = build_contacts_csv([ContactRow(**row) for row in rows], unsubscribed, business.timezone)
    log.info(
        "contacts.exported",
        business_id=str(user.business_id),
        user_id=str(user.id),
        contacts=len(rows),
        filtered=filtered,
    )
    today = datetime.now(UTC).astimezone(ZoneInfo(business.timezone)).date().isoformat()
    return Response(
        content=body,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="contacts-{today}.csv"'},
    )


async def _get_owned_customer(db: AsyncSession, user: AuthUser, contact_id: UUID) -> Customer:
    """The contact if it belongs to the user's business; 404 otherwise (no tenant leak)."""
    customer = await db.get(Customer, contact_id)
    if customer is None or customer.business_id != user.business_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Contact not found")
    return customer


async def _contact_detail(db: AsyncSession, user: AuthUser, contact_id: UUID) -> ContactDetailRead:
    """Build the full contact page payload."""
    row = await get_contact_row(db, user.business_id, contact_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Contact not found")

    message_counts = (
        select(Message.conversation_id, func.count(Message.id).label("message_count"))
        .group_by(Message.conversation_id)
        .subquery()
    )
    conversation_rows = (
        await db.execute(
            select(Conversation, func.coalesce(message_counts.c.message_count, 0))
            .outerjoin(message_counts, message_counts.c.conversation_id == Conversation.id)
            .where(
                Conversation.customer_id == contact_id, Conversation.business_id == user.business_id
            )
            .order_by(Conversation.created_at.desc())
        )
    ).all()
    conversations = [
        ContactConversationRead(
            id=conv.id,
            channel=conv.channel,
            status=conv.status,
            created_at=conv.created_at,
            lead_id=conv.lead_id,
            escalation_status=conv.escalation_status,
            caller_type=conv.caller_type,
            caller_type_reason=conv.caller_type_reason,
            message_count=count,
        )
        for conv, count in conversation_rows
    ]

    lead_rows = (
        await db.execute(
            select(Lead, ServiceCatalogItem.name)
            .outerjoin(ServiceCatalogItem, ServiceCatalogItem.id == Lead.service_id)
            .where(Lead.customer_id == contact_id, Lead.business_id == user.business_id)
            .order_by(Lead.created_at.desc())
        )
    ).all()
    leads = [
        ContactLeadRead(
            id=lead.id,
            stage=lead.stage,
            service_name=service_name,
            conversation_summary=lead.conversation_summary,
            created_at=lead.created_at,
        )
        for lead, service_name in lead_rows
    ]

    business = await db.get(Business, user.business_id)
    timezone = business.timezone if business is not None else "UTC"
    booking_rows = (
        await db.execute(
            select(Booking, ServiceCatalogItem.name)
            .outerjoin(ServiceCatalogItem, ServiceCatalogItem.id == Booking.service_id)
            .where(Booking.customer_id == contact_id, Booking.business_id == user.business_id)
            .order_by(Booking.start_time.desc())
        )
    ).all()
    bookings = [
        ContactBookingRead(
            id=booking.id,
            start_time=booking.start_time,
            status=booking.status,
            service_name=service_name,
            business_timezone=timezone,
        )
        for booking, service_name in booking_rows
    ]

    edits = (
        (
            await db.execute(
                select(ContactEdit)
                .where(
                    ContactEdit.customer_id == contact_id,
                    ContactEdit.business_id == user.business_id,
                )
                .order_by(ContactEdit.created_at.desc())
            )
        )
        .scalars()
        .all()
    )

    return ContactDetailRead(
        **row,
        conversations=conversations,
        leads=leads,
        bookings=bookings,
        edits=[ContactEditRead.model_validate(edit) for edit in edits],
    )


@router.get("/{contact_id}", response_model=ContactDetailRead)
async def get_contact(
    contact_id: UUID,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ContactDetailRead:
    """One contact with their conversations, leads, bookings and edit history. 404 if not found."""
    return await _contact_detail(db, user, contact_id)


@router.patch("/{contact_id}", response_model=ContactDetailRead)
async def update_contact(
    contact_id: UUID,
    payload: ContactUpdate,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ContactDetailRead:
    """Fix a contact's name, phone, email or address, recording each change in the edit history.

    Only fields present in the body change; null or "" clears one. A phone
    change doesn't touch SMS opt-outs: those are keyed on the old number,
    which is what carriers enforce.

    Raises:
        HTTPException 404: not this business's contact.
        HTTPException 422: the phone isn't a usable number (from Pydantic
            for a malformed email).
    """
    customer = await _get_owned_customer(db, user, contact_id)
    updates: dict[str, Any] = payload.model_dump(exclude_unset=True)
    changes: dict[str, tuple[str | None, str | None]] = {}
    for field_name, raw_value in updates.items():
        value = raw_value.strip() if isinstance(raw_value, str) else raw_value
        value = value or None
        if field_name == "phone" and value is not None:
            normalized = normalize_phone(value)
            if normalized is None:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="That doesn't look like a phone number.",
                )
            value = normalized
        if field_name == "email" and value is not None:
            value = str(value).lower()
        old_value = getattr(customer, field_name)
        if old_value != value:
            changes[field_name] = (old_value, value)
    # Applied only after every field validated, so a bad phone saves nothing.
    for field_name, (_old_value, new_value) in changes.items():
        setattr(customer, field_name, new_value)
    if changes:
        await record_contact_edits(
            db, customer, changes, Editor(kind="owner", user_id=user.id, email=user.email)
        )
    return await _contact_detail(db, user, contact_id)


@router.delete("/{contact_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_contact_endpoint(
    contact_id: UUID,
    user: AuthUser = Depends(require_owner),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Delete a contact and their conversations, leads, bookings and queued follow-ups. Owner only.

    Raises:
        HTTPException 403: not an owner (from require_owner).
        HTTPException 404: not this business's contact.
        HTTPException 409: they have an upcoming booking; cancel it first.
    """
    customer = await _get_owned_customer(db, user, contact_id)
    try:
        await delete_contact(db, customer)
    except ContactDeleteBlockedError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This contact has an upcoming booking. Cancel it before deleting them.",
        ) from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{contact_id}/confirm-real", response_model=ContactDetailRead)
async def confirm_real_contact(
    contact_id: UUID,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ContactDetailRead:
    """Mark a contact the caller-type filter hid as real, so they always show. Idempotent.

    Raises:
        HTTPException 404: not this business's contact.
    """
    customer = await _get_owned_customer(db, user, contact_id)
    if customer.confirmed_real_at is None:
        customer.confirmed_real_at = datetime.now(UTC)
        await db.flush()
    return await _contact_detail(db, user, contact_id)


@router.post("/{contact_id}/merge", response_model=ContactDetailRead)
async def merge_contact(
    contact_id: UUID,
    payload: ContactMergeRequest,
    user: AuthUser = Depends(require_owner),
    db: AsyncSession = Depends(get_db),
) -> ContactDetailRead:
    """Fold another contact into this one and delete it. Owner only.

    Raises:
        HTTPException 403: not an owner.
        HTTPException 404: either contact isn't this business's.
        HTTPException 422: the same contact twice.
    """
    keep = await _get_owned_customer(db, user, contact_id)
    merge_in = await _get_owned_customer(db, user, payload.other_id)
    try:
        await merge_contacts(
            db,
            keep,
            merge_in,
            set(payload.take_from_other),
            Editor(kind="owner", user_id=user.id, email=user.email),
        )
    except ContactMergeError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    return await _contact_detail(db, user, contact_id)


async def _read_import(
    file: UploadFile, mapping_json: str | None
) -> tuple[ParsedFile, dict[str, str | None]]:
    """Parse the upload and the owner's column mapping (guessed when none is sent).

    Raises:
        HTTPException 422: the file or mapping can't be used; the detail says why.
    """
    try:
        parsed = parse_csv(await file.read(MAX_IMPORT_BYTES + 1))
        if mapping_json:
            try:
                raw_mapping = json.loads(mapping_json)
            except ValueError as exc:
                raise ImportFileError("The column choices didn't come through. Try again.") from exc
            if not isinstance(raw_mapping, dict):
                raise ImportFileError("The column choices didn't come through. Try again.")
        else:
            raw_mapping = guess_mapping(parsed.headers)
        mapping = validate_mapping(raw_mapping, parsed.headers)
    except ImportFileError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    return parsed, mapping


def _row_read(row: ImportRow) -> ImportRowRead:
    return ImportRowRead(
        line=row.line,
        name=row.name,
        phone=row.phone,
        email=row.email,
        outcome=row.outcome,  # type: ignore[arg-type]
        note=row.note,
        match_name=row.match_name,
    )


@router.post("/import/preview", response_model=ImportPreviewRead)
async def preview_import(
    file: Annotated[UploadFile, File()],
    mapping: Annotated[str | None, Form()] = None,
    user: AuthUser = Depends(require_owner),
    db: AsyncSession = Depends(get_db),
) -> ImportPreviewRead:
    """What importing this CSV would do, without saving anything. Owner only.

    Form fields: `file` (the CSV) and optional `mapping`, a JSON object of
    contact field -> column name. Without one, columns are matched by name.

    Raises:
        HTTPException 403: not an owner.
        HTTPException 422: the file can't be read, or no column has phones or emails.
    """
    parsed, column_mapping = await _read_import(file, mapping)
    plan = await plan_import(db, user.business_id, parsed, column_mapping)
    business = await db.get(Business, user.business_id)
    return ImportPreviewRead(
        headers=parsed.headers,
        mapping=column_mapping,
        rows_total=len(plan.rows),
        new_count=plan.count("new"),
        update_count=plan.count("update"),
        possible_duplicate_count=plan.count("possible_duplicate"),
        skip_count=plan.count("skip"),
        possible_duplicates=[_row_read(r) for r in plan.rows if r.outcome == "possible_duplicate"][
            :PREVIEW_EXAMPLES
        ],
        skipped=[_row_read(r) for r in plan.rows if r.outcome == "skip"][:PREVIEW_EXAMPLES],
        confirmation_text=IMPORT_CONFIRMATION.format(
            business=business.name if business else "this business"
        ),
    )


@router.post("/import", response_model=ContactImportRead, status_code=status.HTTP_201_CREATED)
async def run_import(
    file: Annotated[UploadFile, File()],
    confirmed: Annotated[bool, Form()],
    mapping: Annotated[str | None, Form()] = None,
    past_customers: Annotated[bool, Form()] = False,
    add_possible_duplicates: Annotated[bool, Form()] = True,
    user: AuthUser = Depends(require_owner),
    db: AsyncSession = Depends(get_db),
) -> ContactImport:
    """Import the CSV. Owner only, and only with the confirmation ticked.

    Form fields: `file`, `mapping` (as for the preview), `confirmed` (must be
    true: the owner ticked IMPORT_CONFIRMATION, stored as the consent record),
    `past_customers` (everyone gets the Customer badge) and
    `add_possible_duplicates` (same phone, different name: add as separate
    contacts, the default, or skip them).

    Raises:
        HTTPException 403: not an owner.
        HTTPException 422: not confirmed, or the file/mapping can't be used.
    """
    if not confirmed:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Tick the confirmation before importing.",
        )
    parsed, column_mapping = await _read_import(file, mapping)
    plan = await plan_import(db, user.business_id, parsed, column_mapping)
    business = await db.get(Business, user.business_id)
    return await apply_import(
        db,
        business_id=user.business_id,
        business_name=business.name if business else "this business",
        uploaded_by=Editor(kind="owner", user_id=user.id, email=user.email),
        file_name=file.filename,
        plan=plan,
        past_customers=past_customers,
        add_possible_duplicates=add_possible_duplicates,
    )
