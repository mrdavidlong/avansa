"""Importing the owner's existing customer list from a CSV file (Contacts M4).

Most of a business's customers never talked to the AI, so their list lives in
a spreadsheet or an old system. The owner uploads it; we match each row
against contacts already in Avansa (and against earlier rows of the same
file), fill in what's missing, and add the rest.

Matching is conservative because one phone often belongs to a household
(docs/plans/contacts-and-campaigns.md, "Matching rules"):
- Same email: the same person.
- Same phone and a compatible name (the AI's own rule, `names_compatible`):
  the same person.
- Same phone, different name: a *possible duplicate*. Not merged; the owner
  decides whether to add them as separate contacts.
- An update only fills empty fields; it never overwrites what the owner or
  the AI already set.

The flow is two calls with the same file: `plan_import` (no writes) for the
preview, then `apply_import` once the owner confirms. Both run the same
planning, so what the preview showed is what happens.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.tools.lead_tools import clean_customer_name, names_compatible
from app.agents.tools.phone import normalize_phone
from app.models import ContactImport, Customer
from app.services.contacts import Editor, record_contact_edits

log = structlog.get_logger()

# The confirmation the owner must tick before an import runs, stored verbatim
# on the ContactImport as the consent record. {business} is the business name.
IMPORT_CONFIRMATION = (
    "These are people who are customers of {business} or asked us for service or a "
    "quote, and I'm allowed to contact them. Avansa will send them email only, never "
    "marketing texts, unless they sign up for texts themselves. Each email includes "
    "an unsubscribe link."
)

# The largest file accepted, in rows (excluding the header) and bytes.
MAX_IMPORT_ROWS = 10_000
MAX_IMPORT_BYTES = 5 * 1024 * 1024

# What a CSV column can be mapped to. `name` alone, or `first_name` +
# `last_name` joined, gives the contact's name.
IMPORT_FIELDS: tuple[str, ...] = (
    "name",
    "first_name",
    "last_name",
    "phone",
    "email",
    "address",
    "last_service_date",
)

# Header spellings (lowercased, non-letters removed) recognized for each field,
# so a typical export maps itself without the owner touching anything.
_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "name": (
        "name",
        "fullname",
        "customer",
        "customername",
        "client",
        "clientname",
        "contact",
        "contactname",
    ),
    "first_name": ("firstname", "first", "givenname"),
    "last_name": ("lastname", "last", "surname", "familyname"),
    "phone": (
        "phone",
        "phonenumber",
        "mobile",
        "mobilephone",
        "cell",
        "cellphone",
        "telephone",
        "tel",
        "primaryphone",
    ),
    "email": ("email", "emailaddress", "email1", "primaryemail"),
    "address": ("address", "streetaddress", "serviceaddress", "fulladdress", "street"),
    "last_service_date": (
        "lastservice",
        "lastservicedate",
        "lastjob",
        "lastjobdate",
        "lastvisit",
        "lastvisitdate",
        "lastappointment",
    ),
}

# Date formats accepted for the last service date.
_DATE_FORMATS: tuple[str, ...] = ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%Y/%m/%d", "%m-%d-%Y")

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# How many example rows of each kind the preview lists.
PREVIEW_EXAMPLES = 50


class ImportFileError(ValueError):
    """The file can't be imported (empty, too big, not CSV); the message is shown to the owner."""


@dataclass(frozen=True)
class ParsedFile:
    """A CSV file split into its header and data rows."""

    headers: list[str]
    rows: list[list[str]]  # data rows, each padded to the header's width


def parse_csv(data: bytes) -> ParsedFile:
    """Read a CSV upload.

    Accepts UTF-8 (with or without the BOM Excel adds) and falls back to
    Latin-1, which older exports use. Blank lines are dropped.

    Raises:
        ImportFileError: too big, empty, no header, or more than MAX_IMPORT_ROWS rows.
    """
    if len(data) > MAX_IMPORT_BYTES:
        raise ImportFileError("That file is over 5 MB. Split it into smaller files.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    reader = csv.reader(io.StringIO(text))
    all_rows = [row for row in reader if any(cell.strip() for cell in row)]
    if not all_rows:
        raise ImportFileError("That file is empty.")
    headers = [cell.strip() for cell in all_rows[0]]
    if not any(headers):
        raise ImportFileError("The first row should be the column names.")
    rows = all_rows[1:]
    if len(rows) > MAX_IMPORT_ROWS:
        raise ImportFileError(f"That file has {len(rows):,} rows; the most is {MAX_IMPORT_ROWS:,}.")
    width = len(headers)
    return ParsedFile(headers=headers, rows=[(row + [""] * width)[:width] for row in rows])


def _header_key(header: str) -> str:
    return re.sub(r"[^a-z0-9]", "", header.lower())


def guess_mapping(headers: list[str]) -> dict[str, str | None]:
    """Field -> the header that most likely holds it, or None. Each header is used at most once."""
    mapping: dict[str, str | None] = {name: None for name in IMPORT_FIELDS}
    used: set[str] = set()
    for field_name in IMPORT_FIELDS:
        for header in headers:
            if header not in used and _header_key(header) in _HEADER_ALIASES[field_name]:
                mapping[field_name] = header
                used.add(header)
                break
    return mapping


def validate_mapping(mapping: dict[str, str | None], headers: list[str]) -> dict[str, str | None]:
    """Keep only known fields mapped to real headers.

    Raises:
        ImportFileError: nothing maps to a phone or an email, so no row could be matched or reached.
    """
    clean = {
        name: (mapping.get(name) if mapping.get(name) in headers else None)
        for name in IMPORT_FIELDS
    }
    if clean["phone"] is None and clean["email"] is None:
        raise ImportFileError("Pick the column with phone numbers or the one with emails.")
    return clean


def _parse_date(raw: str) -> datetime | None:
    """A last-service date in a common format, as noon UTC that day; None if unreadable."""
    value = raw.strip()
    for date_format in _DATE_FORMATS:
        try:
            parsed = datetime.strptime(value, date_format)
        except ValueError:
            continue
        return parsed.replace(hour=12, tzinfo=UTC)
    return None


@dataclass
class _Candidate:
    """A contact a row can match: one already in Avansa, or one an earlier row will create."""

    name: str | None
    phone: str | None
    email: str | None
    customer_id: UUID | None = None  # set for contacts already in Avansa
    row_index: int | None = None  # set for contacts an earlier row creates


@dataclass
class ImportRow:
    """One data row of the file and what importing it will do."""

    line: int  # 1-based line in the file, counting the header as line 1
    name: str | None
    phone: str | None  # E.164, or None when missing or unusable
    email: str | None  # lowercased
    address: str | None
    last_service_at: datetime | None
    # new | update | possible_duplicate | skip
    outcome: str
    note: str | None = None  # why it was skipped, or which field was unusable
    match_customer_id: UUID | None = None  # the existing contact it updates or resembles
    match_row_index: int | None = None  # the earlier row it updates or resembles
    match_name: str | None = None  # that contact's name, for the preview


@dataclass
class ImportPlan:
    """What an import will do, row by row."""

    rows: list[ImportRow] = field(default_factory=list)

    def count(self, outcome: str) -> int:
        """How many rows have this outcome."""
        return sum(1 for row in self.rows if row.outcome == outcome)


async def plan_import(
    db: AsyncSession, business_id: UUID, parsed: ParsedFile, mapping: dict[str, str | None]
) -> ImportPlan:
    """Decide, without writing anything, what each row of the file will do.

    Args:
        db: The session (read only here).
        business_id: The tenant; only its contacts are matched.
        parsed: The file.
        mapping: Field -> header, already validated.

    Returns:
        The plan. Rows are matched against existing contacts and against
        earlier rows, so a person listed twice is added once.
    """
    column = {
        name: parsed.headers.index(header) for name, header in mapping.items() if header is not None
    }

    def cell(row: list[str], name: str) -> str:
        return row[column[name]].strip() if name in column else ""

    existing = (
        (await db.execute(select(Customer).where(Customer.business_id == business_id)))
        .scalars()
        .all()
    )
    candidates: list[_Candidate] = [
        _Candidate(
            name=c.name, phone=c.phone, email=(c.email or "").lower() or None, customer_id=c.id
        )
        for c in existing
    ]

    plan = ImportPlan()
    for index, raw in enumerate(parsed.rows):
        line = index + 2
        name = cell(raw, "name") or " ".join(
            part for part in (cell(raw, "first_name"), cell(raw, "last_name")) if part
        )
        name = clean_customer_name(name or None)
        notes: list[str] = []
        raw_phone = cell(raw, "phone")
        phone = normalize_phone(raw_phone) if raw_phone else None
        if raw_phone and phone is None:
            notes.append(f"phone {raw_phone!r} isn't usable")
        raw_email = cell(raw, "email").lower()
        email = raw_email if _EMAIL_RE.match(raw_email) else None
        if raw_email and email is None:
            notes.append(f"email {raw_email!r} isn't usable")
        raw_date = cell(raw, "last_service_date")
        last_service_at = _parse_date(raw_date) if raw_date else None
        row = ImportRow(
            line=line,
            name=name,
            phone=phone,
            email=email,
            address=cell(raw, "address") or None,
            last_service_at=last_service_at,
            outcome="new",
            note="; ".join(notes) or None,
        )
        if phone is None and email is None:
            row.outcome = "skip"
            row.note = row.note or "no phone or email"
            plan.rows.append(row)
            continue

        match = next((c for c in candidates if email and c.email == email), None)
        if match is None and phone:
            same_phone = [c for c in candidates if c.phone == phone]
            match = next((c for c in same_phone if names_compatible(c.name, name)), None)
            if match is None and same_phone:
                row.outcome = "possible_duplicate"
                row.match_customer_id = same_phone[0].customer_id
                row.match_row_index = same_phone[0].row_index
                row.match_name = same_phone[0].name
        if match is not None:
            row.outcome = "update"
            row.match_customer_id = match.customer_id
            row.match_row_index = match.row_index
            row.match_name = match.name
            # What a later row would see: the gaps this row fills.
            match.name = match.name or name
            match.phone = match.phone or phone
            match.email = match.email or email
        else:
            candidates.append(_Candidate(name=name, phone=phone, email=email, row_index=index))
        plan.rows.append(row)
    return plan


async def apply_import(
    db: AsyncSession,
    *,
    business_id: UUID,
    business_name: str,
    uploaded_by: Editor,
    file_name: str | None,
    plan: ImportPlan,
    past_customers: bool,
    add_possible_duplicates: bool,
) -> ContactImport:
    """Carry out a plan: add new contacts, fill gaps in matched ones, record the import.

    Args:
        db: The session; flushed, not committed.
        business_id: The tenant.
        business_name: For the stored confirmation text.
        uploaded_by: The owner (kind "owner", with user id and email).
        file_name: The uploaded file's name, for the record.
        plan: From `plan_import` on the same file and mapping.
        past_customers: The owner said everyone in the file is a past
            customer: each gets the Customer badge.
        add_possible_duplicates: Add same-phone-different-name rows as
            separate contacts (a household); otherwise skip them.

    Returns:
        The ContactImport record with its counts.
    """
    if uploaded_by.user_id is None or uploaded_by.email is None:
        raise ValueError("an import needs the uploading user's id and email")
    record = ContactImport(
        business_id=business_id,
        uploaded_by_user_id=uploaded_by.user_id,
        uploaded_by_email=uploaded_by.email,
        confirmation_text=IMPORT_CONFIRMATION.format(business=business_name),
        file_name=file_name,
        past_customers=past_customers,
        rows_total=len(plan.rows),
    )
    db.add(record)
    await db.flush()

    existing_ids = {row.match_customer_id for row in plan.rows if row.match_customer_id}
    existing = {
        c.id: c
        for c in (
            await db.execute(
                select(Customer).where(
                    Customer.business_id == business_id, Customer.id.in_(existing_ids)
                )
            )
        ).scalars()
    }
    created_by_row: dict[int, Customer] = {}  # row index -> the contact it created
    created = updated = skipped = 0
    for index, row in enumerate(plan.rows):
        if row.outcome == "skip" or (
            row.outcome == "possible_duplicate" and not add_possible_duplicates
        ):
            skipped += 1
            continue
        if row.outcome in ("new", "possible_duplicate"):
            customer = Customer(
                business_id=business_id,
                name=row.name,
                phone=row.phone,
                email=row.email,
                address=row.address,
                source="import",
                import_id=record.id,
                is_past_customer=past_customers,
                last_service_at=row.last_service_at,
            )
            db.add(customer)
            created_by_row[index] = customer
            created += 1
            continue
        # update: an existing contact, or one an earlier row of this file created
        if row.match_customer_id is not None:
            target = existing.get(row.match_customer_id)
        elif row.match_row_index is not None:
            target = created_by_row.get(row.match_row_index)
        else:
            target = None
        if target is None:
            # It matched an earlier row that wasn't added (a skipped possible duplicate).
            skipped += 1
            continue
        changes: dict[str, tuple[str | None, str | None]] = {}
        for field_name in ("name", "phone", "email", "address"):
            value = getattr(row, field_name)
            if value and not getattr(target, field_name):
                changes[field_name] = (None, value)
                setattr(target, field_name, value)
        target.is_past_customer = target.is_past_customer or past_customers
        if row.last_service_at and (
            target.last_service_at is None or row.last_service_at > target.last_service_at
        ):
            target.last_service_at = row.last_service_at
        if row.match_customer_id is not None:
            # A contact already in Avansa: note the import and record the filled
            # gaps in its edit history. (A contact this file just created has no
            # history yet; its later rows only fill it in.)
            target.import_id = target.import_id or record.id
            if changes:
                await record_contact_edits(db, target, changes, uploaded_by)
        updated += 1
    record.created_count, record.updated_count, record.skipped_count = created, updated, skipped
    await db.flush()
    log.info(
        "contacts.imported",
        business_id=str(business_id),
        import_id=str(record.id),
        created=created,
        updated=updated,
        skipped=skipped,
    )
    return record
