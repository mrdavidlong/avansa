"""Contact list CSV export (docs/features/contacts.md, "Export").

Owners download their contact list to keep a copy, load it into their
accounting or field-service software, or move to another email tool. The file
holds exactly the contacts the Contacts page shows with the current filters
(search, stage chip, Customers, Filtered, Quotes waiting), every page of them.

The column headers are names the CSV import recognises, so an exported file
imports back into Avansa without remapping columns.
"""

from __future__ import annotations

import csv
import io
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from app.schemas import ContactRow

# The header row, in column order. Name, Phone, Email, Address and
# "Last job date" are aliases the import maps automatically
# (app.services.contact_import._HEADER_ALIASES).
EXPORT_HEADERS: tuple[str, ...] = (
    "Name",
    "Phone",
    "Email",
    "Address",
    "Stage",
    "Customer",
    "Latest service",
    "Lost reason",
    "Last contact date",
    "Last job date",
    "Added date",
    "Added from",
    "Email unsubscribed",
)

# Stage values as the Contacts page labels them (web/app/app/contacts/contact-format.ts).
_STAGE_LABELS: dict[str, str] = {
    "contacted": "Contacted",
    "lead": "Lead",
    "booked": "Booked",
    "quoted": "Quoted",
    "completed": "Completed",
    "lost": "Lost",
}

# Lost-reason codes (app.models.LOST_REASONS) as the owner picked them on the lead page.
_LOST_REASON_LABELS: dict[str, str] = {
    "price": "Price",
    "competitor": "Went with someone else",
    "estimate_only": "Just wanted an estimate",
    "decided_not_to": "Decided not to do it",
    "no_response": "Never responded",
    "out_of_scope": "Outside our area or services",
    "other": "Other",
}

# Customer.source values (app.models.CONTACT_SOURCES), in plain words.
_SOURCE_LABELS: dict[str, str] = {
    "conversation": "Call, text or chat",
    "import": "CSV import",
    "owner": "Added by the team",
}

# A spreadsheet treats a cell starting with one of these as a formula. Names
# and addresses come from callers and web chat, so a caller could say their
# name is "=HYPERLINK(...)" and have it run when the owner opens the file
# (CSV injection, OWASP). Such cells get a leading apostrophe.
_FORMULA_PREFIXES: tuple[str, ...] = ("=", "+", "-", "@", "\t", "\r")


def _text_cell(value: str | None) -> str:
    """A free-text value made safe to open in Excel or Google Sheets; None becomes ""."""
    if not value:
        return ""
    return f"'{value}" if value.startswith(_FORMULA_PREFIXES) else value


def _phone_cell(phone: str | None) -> str:
    """A stored E.164 phone for the file: US/Canada as "(425) 555-0100", others unchanged.

    The US format reads naturally and doesn't start with "+", so a spreadsheet
    doesn't turn it into a number. International numbers keep their "+": the
    import needs it to tell them from US numbers, and a value we normalised
    ourselves is only "+" and digits, so it can't carry a formula.
    """
    if not phone:
        return ""
    digits = phone[2:]
    if phone.startswith("+1") and len(digits) == 10 and digits.isdigit():
        return f"({digits[:3]}) {digits[3:6]}-{digits[6:]}"
    return phone


def _date_cell(value: datetime | None, tz: ZoneInfo) -> str:
    """A timestamp as the YYYY-MM-DD date it was in the business's timezone; None becomes ""."""
    if value is None:
        return ""
    # SQLite (the test suite) hands back naive datetimes; they were stored as UTC.
    aware = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return aware.astimezone(tz).date().isoformat()


def build_contacts_csv(
    rows: list[ContactRow], unsubscribed_emails: set[str], timezone: str
) -> bytes:
    """The CSV file for a list of contacts.

    Args:
        rows: The contacts, in the order to write them.
        unsubscribed_emails: Lowercased addresses on the business's email
            unsubscribe list, for the "Email unsubscribed" column. Owners
            moving to another email tool need it to keep honouring opt-outs.
        timezone: The business's IANA timezone, e.g. "America/Los_Angeles";
            dates are written as the day they were there.

    Returns:
        UTF-8 bytes with a byte-order mark (so Excel shows accented names
        correctly), a header row, then one row per contact. An empty `rows`
        gives just the header.
    """
    tz = ZoneInfo(timezone)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(EXPORT_HEADERS)
    for row in rows:
        writer.writerow(
            [
                _text_cell(row.name),
                _phone_cell(row.phone),
                _text_cell(row.email),
                _text_cell(row.address),
                _STAGE_LABELS.get(row.stage or "", ""),
                "Yes" if row.is_customer else "No",
                _text_cell(row.latest_service),
                _LOST_REASON_LABELS.get(row.lost_reason or "", ""),
                _date_cell(row.last_contact_at, tz),
                _date_cell(row.last_job_at, tz),
                _date_cell(row.created_at, tz),
                _SOURCE_LABELS.get(row.source, row.source),
                "Yes" if row.email and row.email.lower() in unsubscribed_emails else "No",
            ]
        )
    return buffer.getvalue().encode("utf-8-sig")
