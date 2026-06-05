# Pilot onboarding email template

Canonical email sent to a new pilot business when they're invited to
connect Avansa. The non-negotiable part is the **"Google hasn't verified
this app" callout** — pilots WILL hit that yellow screen during the
Google Calendar consent step while OAuth verification is under review
(submitted 2026-06-04, typical turnaround 4-6 weeks; see
`tasks/prod-setup-status.md` step 7/8). If they don't know it's expected,
they bounce off onboarding at the scariest possible moment.

Keep the callout until the Verification Center flips to approved, then
delete that section (it becomes false — the warning disappears for
everyone automatically, no pilot action needed).

Placeholders: `{{first_name}}`, `{{business_name}}`, `{{dashboard_url}}`
(usually `https://app.avansa.ai`), `{{login_email}}`, `{{calendar_account}}`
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

**2. Connect Google Calendar** (Settings → Integrations → *Connect Google
Calendar*). Sign in with **{{calendar_account}}** — the calendar you want
jobs booked onto. This lets the agent read your availability before
offering a time and write confirmed bookings onto your calendar.

> ⚠️ **You'll see a yellow "Google hasn't verified this app" screen
> during this step. This is expected.** Click **Advanced** → **Go to
> Avansa (unsafe)** to continue. We're currently going through Google's
> standard verification review (submitted June 2026; typical turnaround
> 4-6 weeks). The warning disappears automatically once review completes
> — nothing for you to do at that point. Your calendar data is handled
> per our Limited Use Disclosure: https://avansa.ai/privacy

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
- **After verification approves:** drop the ⚠️ callout, and send a
  one-line follow-up to already-onboarded pilots: *"Google finished
  verifying Avansa — you won't see that 'unverified app' warning anymore
  if you ever reconnect."*
- **support@avansa.ai** is the Google Group (external posting enabled),
  not an alias — it's monitored. Safe to put in front of customers.
