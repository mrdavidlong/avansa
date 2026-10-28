# Pilot onboarding email template

Canonical email sent to a new pilot business when they're invited to
connect Avansa.

> **OAuth verification approved 2026-06-11.** The old "Google hasn't
> verified this app" callout was removed from the template below — the
> warning no longer appears on the consent screen, so telling pilots to
> expect it would be false and alarming. If we ever add a new scope or
> edit the OAuth consent screen, verification resets to pending and the
> warning returns for everyone; re-add the callout then (git history has
> the wording). See `tasks/prod-setup-status.md`.

Placeholders: `{{first_name}}`, `{{business_name}}`, `{{dashboard_url}}`
(usually `https://frontoffice.avansa.ai/login`), `{{login_email}}`, `{{calendar_account}}`
(the Google account whose calendar the agent should book into).

---

**Subject:** Your Avansa front office is ready — 5 minutes to go live

Hi {{first_name}},

Welcome aboard — {{business_name}}'s AI front office is set up and ready
for you. It answers calls and web chats, captures every lead, and (once
you connect your calendar) books jobs straight onto your schedule.

Here's the 5-minute setup:

**1. Sign in.** Go to {{dashboard_url}} and log in as `{{login_email}}`.
You'll land on your dashboard — leads and conversations show up here in
real time.

**2. Connect Google Calendar** (Settings → Appointment Booking → *Book on a
calendar* → *Connect Google Calendar*). Sign in with **{{calendar_account}}** — the calendar you want
jobs booked onto. This lets the agent read your availability before
offering a time and write confirmed bookings onto your calendar. Your
calendar data is handled per our Limited Use Disclosure:
https://avansa.ai/privacy

**3. Turn on booking when you're ready** (Settings → Availability).
Booking starts **off** — until you flip it on, the agent captures each
caller's preferred time onto the lead instead of offering specific slots,
so you stay in control while you get comfortable. Owner-approval mode is
on by default for your first 14 days: you approve bookings before they're
confirmed.

That's it. Try it now — call your number or open the chat widget on your
site and book a test job. It'll land on the calendar you just connected.

Reply to this email or reach us at support@avansa.ai with anything at all
— I'm watching this inbox during your pilot.

— David
Avansa

---

## Notes for whoever sends this

- **Owner-approval / booking-off framing** mirrors the real product
  defaults (CLAUDE.md working principle #3): booking is off by default
  per business and owner-approval is on for the first 14 days. Don't
  promise auto-booking out of the gate — it's opt-in.
- **`calendar_account` matters.** The agent books into whichever Google
  account the owner authorizes in step 2. For multi-location or
  shared-calendar setups, confirm which calendar before sending.
- **Verification approved 2026-06-11** — the ⚠️ callout has been dropped.
  Send a one-line follow-up to any pilots onboarded *before* that date:
  *"Google finished verifying Avansa — you won't see that 'unverified app'
  warning anymore if you ever reconnect."*
- **support@avansa.ai** is the Google Group (external posting enabled),
  not an alias — it's monitored. Safe to put in front of customers.
