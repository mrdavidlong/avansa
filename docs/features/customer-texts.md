# Texts to customers: "your appointment moved"

## What it is

When the business moves a booking, Avansa texts the customer the new time
from the shared Avansa number. Live for every business.

Avansa's only other customer text is the booking link the AI texts on a phone
call in `booking_link` mode (see CLAUDE.md, booking modes). In web chat
nothing is texted: the AI puts the link straight into the chat.

## Who it's for and why

The owner who moves a job: "I moved Sam from 9 to 11 because the morning job
ran long." Without a text, Sam shows up at 9. Avansa's Google events have no
attendees, so Google never told the customer either. PRD §8's owner-edit flow
says an edit notifies the customer.

## How people use it

**Calendar.**
1. The owner drags a booking to a new time. The confirm dialog says "We'll
   text Sam the new time" (or that there's no phone on file).
2. After **Move booking**, a banner above the grid says "Texted Sam the new
   time", or why not (opted out, no phone, texting not set up, send failed),
   each with "Let them know the new time yourself."

**Booking page.** The owner edits the start time and saves. The page reloads
with the same banner.

The text, in the business's timezone:

> Hi Sam, Mike's HVAC moved your appointment on Tue Nov 17 from 9:00 AM to
> 11:00 AM. Questions? Call (425) 555-0100. Reply STOP to opt out.

A move to another day names both days. With no business phone the
"Questions?" line is left out. Placeholder names like "unknown" give "Hi,"
with no name.

## How it works

```
PATCH /bookings/{id} (new times) ─┐
POST /bookings/{id}/reschedule ───┴─► adapter.reschedule_booking (overlap check, Google sync)
                                        │
                                        ▼
                     booking_notifications.text_customer_booking_moved
                        │  skip: start unchanged / new time already past / no phone
                        ▼
                     send_sms  → opted_out | skipped_no_creds | sent | error
                        │
                        ▼
                     ToolLog "booking_moved_text" + BookingRead.customer_text_status
```

- **Only the business's moves text.** When a customer reschedules with the AI
  on a call or chat, they already know the new time, so the AI tools don't
  call this.
- **The move never fails because of the text.** The booking is already moved;
  the outcome rides back on `customer_text_status`, and the dashboard turns it
  into words with `web/app/lib/moved-text-notice.ts`.
- **Business phone** is shown as "(425) 555-0100" for US numbers
  (`booking_notifications.display_phone`).

Key files: `api/app/services/booking_notifications.py`,
`api/app/api/v1/bookings.py`, `web/app/app/calendar/calendar-grid.tsx`,
`web/app/app/bookings/[id]/page.tsx`, `web/app/lib/moved-text-notice.ts`.

## Guardrails

- Every text ends "Reply STOP to opt out", and `send_sms` checks the opt-out
  ledger on every send.
- Each attempt, sent or not, writes a `booking_moved_text` tool log with the
  number, the body and the outcome.
- Tenant isolation: the move endpoints filter by `user.business_id`.
- When testing, use your own phone number. A made-up number that doesn't exist
  just fails to send; a borrowed real number gets a real text.

## Setup and operations

Real texts need Twilio creds and A2P 10DLC registration:
[SMS_AND_FOLLOWUPS_SETUP.md](../SMS_AND_FOLLOWUPS_SETUP.md). The A2P campaign's
sample messages should include the appointment-moved text.

## Known limits

- Inbound texts aren't a conversation, so a customer can't reply "that doesn't
  work". The text gives the business phone instead.
- Cancelling a booking doesn't text the customer yet.

## Tests

- `api/tests/test_booking_moved_text.py`: message wording, phone display, and
  both move endpoints (sent, no phone, past, status-only edit, 409).
- `api/tests/agents/test_send_booking_link.py`: the booking link on a phone
  call and in web chat.
- `web/app/lib/moved-text-notice.test.ts`: the banner wording for every status.

## History

- BACKLOG item "Tell the customer when the owner moves their booking"
  (2026-11-16). Shipped 2026-11-18 (PR #123).
- PR #123 also added an SMS test mode (customer texts only to the team list).
  It was made opt-in the same day (PR #124) and then removed (2026-11-18):
  the founder judged that an owner switching it on by accident, and their
  customers silently missing texts, was a bigger risk than its testing value.
