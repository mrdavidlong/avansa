# Texts to customers: test mode and "your appointment moved"

## What it is

Avansa texts customers from the shared Avansa number in two cases: the AI
texts a booking link on a phone call (`booking_link` mode), and the business
moves a booking, so the customer learns the new time. Both go out by default.
An owner who is testing can turn on **SMS test mode**: a text meant for a
customer then only goes out when the number belongs to someone on the
business's Team & alerts list; every other one is logged and not sent.

Live: both, texting customers by default. Test mode is in Settings → Team &
alerts → **Texts to customers**. Web chat never texts: in booking-link mode the
AI puts the link straight into the chat, test mode or not.

## Who it's for and why

- **The owner who moves a job.** "I moved Sam from 9 to 11 because the morning
  job ran long." Without a text, Sam shows up at 9. Avansa's Google events have
  no attendees, so Google never told the customer either. PRD §8's owner-edit
  flow says an edit notifies the customer.
- **Whoever is testing.** Testers give the AI fake numbers and other people's
  real numbers, and prod Twilio is live: a real booking-link text went out on
  2026-06-24. Turning test mode on keeps those strangers from getting texts
  while testing.

## How people use it

**Moving a booking (Calendar).**
1. The owner drags a booking to a new time. The confirm dialog says "We'll text
   Sam the new time" (or that there's no phone on file).
2. After **Move booking**, a banner above the grid reports what happened:
   "Texted Sam the new time", or why not (test mode, opted out, no phone,
   texting not set up, send failed), each with "Let them know the new time
   yourself."

**Moving a booking (booking page).** The owner edits the start time and
saves. The page reloads with the same banner.

**Test mode.** Settings → Team & alerts → Texts to customers shows a green
"Live: customers get texts" box. **Turn on test mode** switches it on in one
click and shows an amber "Test mode: texts to customers are not sent" box.
**Start texting customers** asks for a second click ("Yes, text real
customers") before turning it off again.

**Web chat (booking-link mode).** The customer asks to book; the AI pastes the
owner's booking link into the chat. Nothing is texted, so test mode doesn't
apply.

The text itself, in the business's timezone:

> Hi Sam, Mike's HVAC moved your appointment on Tue Nov 17 from 9:00 AM to
> 11:00 AM. Questions? Call (425) 555-0100. Reply STOP to opt out.

A move to another day names both days. With no business phone the "Questions?"
line is left out. Placeholder names like "unknown" give "Hi," with no name.

## How it works

```
PATCH /bookings/{id} (new times) ─┐
POST /bookings/{id}/reschedule ───┴─► adapter.reschedule_booking (overlap check, Google sync)
                                        │
                                        ▼
                     booking_notifications.text_customer_booking_moved
                        │  skip: start unchanged / new time already past / no phone
                        ▼
                     send_sms(..., customer_of=business)
                        1. invalid number?           → invalid_number
                        2. opted out (STOP)?         → opted_out
                        3. test mode and not a team
                           member's number?          → suppressed_test_mode (logged, not sent)
                        4. no Twilio creds?          → skipped_no_creds
                        5. Twilio                    → sent | error
                        │
                        ▼
                     ToolLog "booking_moved_text" + BookingRead.customer_text_status
```

Rules, and where they live:

- **Test mode is off unless switched on.** `app.models.business_sms_test_mode()`
  reads `settings_json.sms_test_mode`; only an explicit `true` means test mode.
  A missing key means the business texts customers (founder's call,
  2026-11-18: customers who ask for the link must get it). No business at all
  counts as test mode.
- **One choke point.** `app.services.sms.send_sms` takes a required
  keyword-only `customer_of`. Customer texts pass the business; team texts
  (alerts, live-transfer heads-ups, the "Reply YES" consent request) pass
  `None` and are never held back. With no default, a new caller has to choose.
- **The allowlist is the Team & alerts list.** `sms.is_team_number()` matches
  the destination against that business's `alert_recipients.phone` values, in
  E.164 form. Another business's list doesn't count.
- **Opt-out wins.** A STOP is reported as `opted_out` even for a team number.
- **Only the business's moves text.** When a customer reschedules with the AI
  on a call or chat, they already know the new time, so the AI tools don't
  call this.
- **The move never fails because of the text.** The booking is already moved;
  the outcome rides back on `customer_text_status`, and the dashboard turns it
  into words with `web/app/lib/moved-text-notice.ts`.

Key files: `api/app/services/sms.py`, `api/app/services/booking_notifications.py`,
`api/app/api/v1/bookings.py`, `web/app/app/calendar/calendar-grid.tsx`,
`web/app/app/bookings/[id]/page.tsx`, `web/app/app/settings/alerts-tab.tsx`.

## Guardrails

- Every customer text ends "Reply STOP to opt out", and the opt-out ledger is
  checked on every send.
- Each attempt, sent or not, writes a `booking_moved_text` tool log with the
  number, the body and the outcome, so there's an audit trail of what was or
  would have been sent. A test-mode hold also logs `sms.suppressed_test_mode`
  with the body.
- Tenant isolation: the move endpoints already filter by `user.business_id`,
  and the allowlist query filters by the booking's business.

## Setup and operations

Real texts need Twilio creds and A2P 10DLC registration:
[SMS_AND_FOLLOWUPS_SETUP.md](../SMS_AND_FOLLOWUPS_SETUP.md). The A2P campaign's
sample messages should include the appointment-moved text before a live
business uses it.

Turn test mode on before testing with fake or borrowed numbers. To still get
real texts on your own phone in test mode, add your number to the business's
Team & alerts list (untick "Text alerts" if you don't want its alerts).

## Known limits

- Inbound texts aren't a conversation, so a customer can't reply "that doesn't
  work". The text gives the business phone instead.
- Cancelling a booking doesn't text the customer yet.
- The Calendar dialog can't tell in advance that test mode will hold the text;
  the banner after the move says so.

## Tests

- `api/tests/test_sms_test_mode.py`: the test-mode reader and the guard in
  `send_sms` (customer vs team, allowlist format matching, other business's
  list, opt-out precedence).
- `api/tests/test_booking_moved_text.py`: message wording and both move
  endpoints (sent, test-mode hold, no phone, past, status-only edit, 409).
- `api/tests/agents/test_send_booking_link.py`: the booking link on a phone
  call (texted by default, held in test mode) and in web chat (shared in the
  chat, test mode or not).
- `web/app/lib/moved-text-notice.test.ts`: the banner wording for every status.

## History

- BACKLOG items "Test-mode guard for texts to customers" (2026-10-01) and
  "Tell the customer when the owner moves their booking" (2026-11-16).
- Shipped together on 2026-11-18 (PR #123), with test mode on by default.
- Same day: the founder made texting customers the default and test mode an
  opt-in, so a customer who asks for the booking link gets it.
