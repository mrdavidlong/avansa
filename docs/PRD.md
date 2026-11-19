# Avansa PRD v3

**AI front office for service businesses.** Date: 2026-05-10.

---

## 1. One-line product

Avansa is the AI front office that answers, qualifies, books, and follows up — so service businesses stop losing revenue to missed calls and slow replies.

## 2. Positioning

**Customer-facing:** *"The AI receptionist that books, not just answers. Set up in an hour. Works with your existing calendar."*

**Investor-facing:** *"We're starting with the high-ROI AI receptionist wedge in home services, then expanding into a horizontal AI front-office platform for every appointment-driven service business."*

**Vision:** *"Avansa is building AI Employees for businesses, starting with an AI front office for service businesses. Our first product answers phone calls and website chats, qualifies leads, books appointments, answers customer questions from company knowledge, and follows up automatically so businesses stop losing revenue from missed calls and slow replies. We are starting with home services, where missed calls directly mean lost jobs. Long term, Avansa expands into AI Employees across industries: hotel agents that book rooms, ecommerce agents that check orders and handle refunds, and IT agents that resolve support tickets."*

## 3. The wedge: home services

V1 sells into home services (HVAC, plumbing, electrical, cleaning, landscaping, pest control). Why:

- David has direct domain experience from Porch.com lead platform
- High ticket value ($450 per booking) means strong ROI math
- Buyers are operators, not enterprises — short sales cycles, low procurement friction
- After-hours and on-job missed calls are universal, painful, quantifiable

Architecture is **vertical-flexible**: the same product extends to med spa, massage, salon, dental, chiropractic, legal intake by changing service catalog templates and intake schemas. No code rewrite.

## 4. Why now

- Voice AI quality crossed the "indistinguishable from a great receptionist" line in 2024
- LLM cost per call dropped 10x in 18 months — receptionist pricing is now SMB-viable
- Service businesses have post-COVID labor shortages and rising customer expectations for instant response
- Incumbents (ServiceTitan, GoHighLevel, Boulevard, NexHealth) are adding AI features, validating the category and creating an opening for a focused, vertical-first player

## 5. Target users

| Persona | Pain | What Avansa does |
|---|---|---|
| Owner-operator (1–10 employees) | Can't answer every call while running the business | Answers 24/7, books, reports recovered revenue weekly |
| Front-desk / spouse-doing-front-desk | Manual intake, scheduling, callbacks, reminders | Pre-qualifies, books valid slots, drafts replies, handles follow-ups |
| Multi-location SMB | Inconsistent lead handling across locations | Standardizes scripts, knowledge, and booking rules |

## 6. V1 promise

Answer → qualify → book → follow up → sync. Live in an hour. Visible recovered revenue in week one.

## 7. Information architecture

| Area | Purpose | V1 contents |
|---|---|---|
| Home | Public marketing + waitlist + demo | Hero, problem, how-it-works, stats, founder, voice demos, waitlist |
| Overview | Daily operating dashboard | Total leads (all-time + 30d), total bookings (30d + today), revenue recovered ($450 × AI-sourced leads), needs attention, recent activity |
| Inbox | Unified conversation workbench | Chat / phone summary / SMS / missed calls; human takeover; quick reply |
| Leads | Pipeline of opportunities | List, stage, intake, customer history, suggested booking |
| Bookings | Appointment operations | List, edit, reschedule, cancel, reassign, sync state, setup |
| Calendar | See the week at a glance | Week/day grid of bookings beside the owner's Google Calendar events (read-only); drag a booking to move it |
| Follow-ups | Outreach queue | Due / overdue / scheduled / sent; missed-call recovery; quote follow-up |
| Settings | Business setup | Service catalog, calendar integration, knowledge sources, channels |

**Cut from earlier drafts:** "Agents" as a top-level nav. It's a setup-time concern, not a daily workflow. Moved into Settings.

## 8. V1 core workflows

### 8.1 Web chat → booked appointment
Customer opens chat → Avansa asks intake questions using shared knowledge → creates lead → checks calendar → books valid slot → sends confirmation → logs everything.

### 8.2 Missed call recovery

#### Intended end-to-end flow (V1 design)

```
1. Customer calls the owner's business number
2. Owner doesn't answer (on a job, busy, after-hours)
3. Twilio detects the missed call and fires a webhook to our API
4. API creates:
     - Customer row (phone number from caller ID)
     - Lead row (source="missed_call", stage="new")
     - Followup row (trigger_type="missed_call_recovery", due_at=now+60s, status="pending")
5. Background worker (Inngest) fires the SMS at due_at:
     "Hi, this is [Business Name]. We missed your call — what can we help you with?"
6. Customer replies → AI conducts intake over SMS → creates booking
7. Lead appears in owner's Inbox with full SMS transcript
8. Lead stage advances: new → qualified → booked as the conversation progresses
```

The SMS conversation is AI-driven text (not a link to call back). The same intake tools used by voice and chat handle the SMS thread.

#### Current implementation status

The **data model** for this flow exists and is fully wired: `Lead`, `Followup`, `Conversation`, and `Message` rows all support missed-call leads. The Vapi webhook handler (`api/app/api/v1/vapi.py`) handles live AI voice calls end-to-end.

**Not yet built (V1 implementation items):**
- Twilio missed-call webhook receiver (endpoint that creates the Lead + Followup when a call goes unanswered)
- Follow-up background worker (Inngest job that reads `status="pending"` rows and fires them via Twilio SMS at `due_at`)
- Inbound SMS reply handler (Twilio webhook that routes a customer's SMS reply into the AI conversation loop)

#### Demo story (a16z May 17)

The three missed-call leads in the demo (`David Chen / Furnace repair`, `Emma Wilson / Furnace tune-up`, and the booked `Carlos Ramirez / AC tune-up`) are **manually seeded** rows that represent what the system will create automatically once the Twilio webhook is wired. They are tagged `source="missed_call"` and show as "Recovered" leads in the KPI and in the Overview page's Recent Activity feed.

If these leads are not visible on the Leads page, run `make seed` from the `api/` directory to re-apply the seed data.

#### Why missed calls still happen even with AI voice

Avansa voice (§8.3) only answers calls forwarded to the AI line. Forwarding requires the owner to configure their existing business number — a one-time setup that may not happen on day one. Additionally, if the owner is already on a call (busy), conditional forwarding may not trigger. Missed-call SMS recovery is the **zero-setup complement**: it requires only a Twilio webhook and works regardless of whether voice AI is active.

**Lead source tagging:** `source=missed_call` for SMS recovery leads, `source=vapi_inbound` for AI-answered voice calls. Both count toward the "Revenue Recovered" KPI.

#### Detecting missed calls on AT&T / T-Mobile numbers (not Twilio)

Most small service business owners use a personal AT&T or T-Mobile cell as their business number. Twilio has no visibility into calls that never touch Twilio infrastructure. There are three patterns, in order of V1 priority:

**Pattern A — Twilio-provisioned business line (best, V1 default for new signups)**
Owner uses a Twilio/Vapi-provisioned local number as their advertised business line. All calls flow through Twilio, so Twilio detects no-answers natively and fires our webhook. The owner's personal cell is never the customer-facing number. This is the cleanest path and the onboarding default for new Avansa customers.

**Pattern B — Proxy routing through Twilio (V1, for owners keeping their existing number)**
Owner keeps their AT&T/T-Mobile number but sets up unconditional forwarding to a Twilio "tracking" number. Twilio rings the owner's real cell via a bridge (simultaneous ring). If the owner answers: Twilio bridges the call transparently. If no answer: Twilio detects the miss and fires our webhook. The customer calls the AT&T number; everything else flows through Twilio. This requires a one-time Twilio number provision and a forwarding code on the owner's carrier.

**Pattern C — Number porting (V1.1)**
Owner ports their existing AT&T/T-Mobile number to Twilio. Avansa handles the port-in request. After porting, full call-event visibility without any forwarding setup. Best long-term UX, but porting has a 1–3 week carrier delay and some owners resist giving up a personal number.

**What we cannot do:** detect missed calls on a carrier number that *never* routes through Twilio at any point. If an owner's AT&T number goes straight to AT&T voicemail without forwarding, we have no signal. Pattern A or B is a prerequisite.

For the a16z demo: Pattern A is assumed (Mike's HVAC has a Twilio/Vapi number provisioned during onboarding).

### 8.3 AI-answered phone call (after-hours or fallback)
Phone rings → owner doesn't pick up within N rings → call forwards to Vapi AI line → AI assistant answers, conducts intake → books → texts customer a confirmation → owner sees full transcript and booking in dashboard next morning.

### 8.4 Owner edit / cancel / reschedule
Owner opens booking → edits in Avansa → syncs to Google Calendar → notifies customer (a text with the new time, see [features/customer-texts.md](features/customer-texts.md)) → timeline event logged.

### 8.5 Follow-up

Follow-ups are **proactive, scheduled outreach** that Avansa sends on behalf of the business. They are not reactive (like inbox replies) — they are queued actions created by system events and executed by a background worker (Inngest job in V1).

**Why follow-ups matter:** Most revenue loss in service businesses is not from bad calls — it's from silence after the call ends. A technician misses a call while on the job. A customer gets a quote but doesn't hear back for three days. A completed job gets no review request. Follow-ups close those gaps automatically.

#### Four follow-up types

| Trigger type | What creates it | Default timing | Channel |
|---|---|---|---|
| `missed_call_recovery` | Call rings the business, owner doesn't answer | 60 seconds after missed call | SMS |
| `quote_followup` | Lead created (stage: new or qualified) but no booking made | 24h, then 72h, then 7 days | SMS |
| `appointment_reminder` | Booking created in `scheduled` state | 24h before appointment start | SMS |
| `review_request` | Booking moves to `completed` | 24h after appointment end | SMS |

#### How a follow-up is created

System events (missed call webhook, lead creation, booking state change) trigger follow-up row creation in the `followups` table:

```
Event occurs (e.g., missed call detected via Vapi/Twilio webhook)
  → INSERT Followup(
       trigger_type = "missed_call_recovery",
       lead_id      = <linked lead if one exists>,
       channel      = "sms",
       due_at       = now() + 60 seconds,
       status       = "pending",
       payload_json = { customer_phone, business_name, message_text }
    )
```

For multi-step sequences (quote_followup), all three rows are created upfront with staggered `due_at` values. The sequence is cancelled as a group if the lead books before a later step fires.

#### Follow-up status lifecycle

```
pending → sent          (auto-sent by background worker at due_at)
pending → dismissed     (owner cancels, or lead books, or customer replies "stop")
sent    → (resolved)    (no further action needed)
pending → failed        (Twilio delivery failure)
```

- **`pending`**: queued, not yet sent. Owner can see the message in the dashboard and dismiss it before it fires.
- **`sent`**: delivered; `sent_at` timestamp recorded. No further action unless customer replies.
- **`dismissed`**: owner cancelled it, or system auto-dismissed because the lead booked.
- **`failed`**: delivery error; shown in dashboard for owner awareness.

Follow-ups fire automatically at `due_at` — no approval step required. The owner's control is **dismiss before it sends**, not approve before it sends. This keeps the workflow simple and low-friction; owners don't need to babysit a queue to get value.

**Future consideration (V1.5):** Owner approval mode — hold follow-ups in `pending` until explicitly approved, for pilots that want tighter control before trusting the system.

#### How a follow-up is resolved

A follow-up is "resolved" when it reaches a terminal status (`sent`, `dismissed`, `failed`). Three resolution paths:

1. **Auto-sent by background worker.** The Inngest job checks for `status="pending"` rows with `due_at ≤ now()` and fires them via Twilio. Sets `status="sent"`, `sent_at=now()`.

2. **Owner-dismissed.** Owner opens the Follow-ups tab, previews the queued message, clicks Dismiss. Sets `status="dismissed"`. Cannot be undone.

3. **Auto-dismissed by system.** If a lead books (stage moves to "booked"), all `pending` follow-ups linked to that `lead_id` are set to `dismissed`. Same if a customer replies with "stop" or "no thanks" — that reply triggers a dismissal of all remaining steps in the sequence.

#### Owner dashboard view (Follow-ups tab)

- **Overdue**: `status="pending"`, `due_at` in the past — shown with a red badge; something failed to fire or needs attention.
- **Due**: `status="pending"`, `due_at` is today — ready to send.
- **Scheduled**: `status="pending"`, `due_at` is in the future — upcoming in the queue.
- **Sent / Dismissed**: history view; filterable.

### 8.6 Booking status lifecycle

Every booking moves through a well-defined set of statuses that determine downstream automation (follow-ups, lead stage sync, calendar sync):

```
scheduled → completed      (job done; triggers review-request follow-up)
scheduled → cancelled      (soft delete; keeps record for audit; timeslot freed)
scheduled → rescheduled    (time updated in-place; old time freed; triggers reschedule notification)
scheduled → no_show        (customer didn't show; triggers no-show follow-up in future)
```

**Status definitions:**

| Status | Meaning | Owner action |
|---|---|---|
| `scheduled` | Booked and confirmed; appointment is upcoming | Default state on creation |
| `completed` | Appointment occurred successfully | Mark after job is done — this is the "lead won" signal (triggers review-request follow-up) |
| `cancelled` | Appointment cancelled; record kept for audit history | Owner cancels via booking detail page |
| `no_show` | Customer missed the appointment | Mark manually |

**Lead stage sync:** Lead stages (`new → qualified → booked`) are independent from booking status. `booked` is set when a booking is created. The `completed` booking status is the win signal — it triggers the review-request follow-up. No manual lead stage update is required.

**Rescheduling (V1):** Owner edits the start/end time directly on the booking detail page. The booking stays in `scheduled` status. Calendar picker with availability-dot UI is planned for V1.5.

### 8.7 Google Calendar integration — connect/disconnect behavior

Google Calendar is opt-in per business via Settings → Appointment Booking (the "Book on a calendar" option). The owner authenticates with OAuth; from that point, Avansa creates a Google Calendar event for every new booking and updates/deletes it on reschedule/cancel.

**Turning ON Google Calendar:**
- Only bookings created **after** the connection point sync to Google Calendar.
- Existing bookings (created when native was active) stay as `external_system = "native"` — they are not exported retroactively.
- The Settings UI states this explicitly: *"Existing bookings won't be exported. Only new bookings will sync."*
- Rationale: back-syncing risks duplicates if the owner has already manually added appointments to their calendar.
- **V1.5:** After connecting, offer an optional "Export upcoming bookings to Google Calendar" action. This is a one-time, user-triggered export — not automatic. UI would show a count of eligible bookings and let the owner confirm before exporting.

**Turning OFF Google Calendar:**
- All **upcoming** bookings that were synced to Google Calendar are re-labeled in Avansa: `external_system → "native"`, `sync_status → "synced"`, `external_booking_id → NULL`. They continue to appear in Avansa but are no longer managed via Google.
- **Past** bookings keep their original `external_system = "google_calendar"` label (historical audit trail).
- Google Calendar events for those bookings are **not deleted** — they remain in the owner's calendar as a read-only record.
- The disconnect confirmation dialog states all of this before the owner confirms.
- Rationale: "syncing back to native" has no meaning — Avansa's DB is the source of truth for all booking data regardless of `external_system`. There is nothing to import.

**Sync state on the Bookings page:**
| `external_system` | `sync_status` | Meaning |
|---|---|---|
| `native` | `synced` | Managed in Avansa only |
| `google_calendar` | `synced` | In Avansa + Google Calendar, in sync |
| `google_calendar` | `pending` | Created in Avansa, Google Calendar write in flight |
| `google_calendar` | `error` | Google Calendar write failed; will retry |

**Bidirectional sync (both directions implemented):**

*Avansa → GCal:* Every create/reschedule/cancel in Avansa is immediately reflected in Google Calendar via the GoogleCalendarAdapter.

*GCal → Avansa:* When a technician moves or deletes an event directly in Google Calendar, Avansa is notified via Google Calendar push notifications and updates or cancels the matching booking automatically. Requires `WEBHOOK_URL` to be set to a publicly reachable URL (ngrok in dev, deployed API in prod). See ARCHITECTURE.md §4 for the full flow and sync-loop prevention design.

### 8.7.1 Calendar view (`/calendar`)

A week or day grid of the business's bookings, drawn in the business's timezone. When Google Calendar is connected, the owner's **other** events on that calendar (dentist, supplier visit, day off) appear beside the bookings, so the owner can see why a time isn't offered. Events marked busy show as striped blocks. Events marked free (including declined invites) show as dashed blocks, because they don't block the AI's availability. Each booking's own Google event is hidden so it doesn't appear twice.

- **Bookings are editable.** Click opens the booking. Drag (mouse or pen) moves it to a new time or day after a confirm dialog, through the same reschedule path as the booking page: overlap checks, Google sync. The customer is texted the new time (unless there's no phone for them or they opted out), and a banner after the move says whether they were. Only upcoming, scheduled bookings can be dragged. On touch screens, a tap opens the booking instead, so a swipe can't move one by accident.
- **Google events are read-only, by decision (2026-11-16).** Avansa never edits, moves or deletes the owner's own Google events. A wrong delete of someone's personal appointment breaks trust (§11). Editing them properly means recurring series, attendee invites and reminders, which is a calendar client and outside our scope (§9). The owner only needs to *see* them here. Clicking one shows its details and an "Open in Google Calendar" link.
- **A failed Google read is never silent.** If Google can't be read, the bookings still show, with a banner saying to reconnect (revoked access) or refresh (outage). The page never shows a calendar that looks complete but is missing the Google events.

### 8.8 Phone integration via call forwarding (V1 default)
Most service businesses don't want to switch phone numbers. Avansa accommodates this with conditional call forwarding:

Avansa provisions a Vapi phone number for the business (the "AI line")
The owner configures their existing business line — mobile, landline, or VoIP/PBX — to forward calls to the AI line after N rings (typically 4–5) or when busy/unavailable
When the owner picks up, the customer talks to a human. When they don't, the call rolls over to Avansa and is handled by the AI

Setup pattern by line type:

Mobile: carrier-specific codes for conditional forward (e.g. AT&T **61*<number>#, T-Mobile **61*<number>**<rings>#); Avansa provides a per-carrier setup guide during onboarding
Landline: carrier's no-answer / busy forwarding feature (usually a star code, e.g. *71 / *73)
VoIP / PBX (RingCentral, OpenPhone, Dialpad): add the Avansa line as a no-answer forwarding target in the PBX admin

Port-in (full number takeover) deferred to V1.1.

## 9. V1 scope decisions (what we are and are not building first)

**In V1:**
- Web chat widget (embeddable)
- AI phone answering via Vapi
- Missed-call recovery via SMS (Twilio)
- Google Calendar integration (one calendar per business in V1)
- Shared business knowledge base with RAG
- Lead + booking + follow-up operational data
- Owner dashboard with all 7 IA areas above
- Weekly recovered-revenue email report

**Explicitly not V1:**
- Multi-provider scheduling (one calendar/resource per business)
- Multi-location management
- Vertical-specific compliance (HIPAA, conflict checks)
- Generic agent builder / marketplace
- CRM replacement features (pipelines, tags, custom fields, drip sequences/automations). A contact list (with CSV import and export) and one-off email campaigns are in scope as of 2026-11-16: see `docs/features/contacts.md`
- Email as a general customer channel (chat + phone + SMS is enough). Exception: replies to a campaign email go to the AI (same plan, M5)
- Lead scoring
- Per-document agent permissions (one shared knowledge base, simple on/off toggle)

> **Intended scope vs. what's actually shipped.** This section describes the V1
> *product intent*. For the live implementation status of every capability (some
> items above are designed but not yet wired), the source of truth is
> `docs/ARCHITECTURE.md` → "Version status at a glance."

### 9b. Post-V1 feature definitions (glossary)

Short definitions for roadmap terms used across the docs, so their meaning is in
one place:

- **Lead scoring** — rank leads by how worth-it they are to pursue (likelihood to
  book, urgency, and job value) so the owner works the hottest leads first. A
  `leads.score` column exists but nothing computes it yet.
- **Dynamic intake per service** — ask *different* intake questions depending on
  the service requested, driven by each service's `intake_schema_json` (e.g. a
  furnace repair asks "system age?"; Botox asks "pregnant or nursing?"). Today
  intake is a fixed set of questions regardless of service; the per-service schema
  column is seeded but not yet read by the agent.
- **Follow-up automation** — automatically create and send timed SMS nudges:
  missed-call recovery, quote follow-up (24h/72h/7d), appointment reminder (24h
  before), and review request (24h after completion). See §8.5 / §10; today the
  table and review API exist but no job creates or sends them.
- **Missed-call recovery** — when a forwarded call goes unanswered, auto-text the
  caller within ~60s to recover the lead. See §8.2.
- **Returning-customer continuity** — recognize a repeat customer by phone number
  across *both* web and phone, and carry their prior lead/booking plus a short
  summary into the new conversation (so they can reschedule/cancel across
  sessions) — not a word-for-word replay of the old transcript. Today each
  conversation is siloed; this is a V1.5 item (see `docs/BACKLOG.md`).
- **Specialized agents** — instead of one concierge agent doing everything, split
  the work into focused sub-agents (qualification, booking, follow-up). The
  `agents` table already has rows per type, but only `concierge` runs. Tradeoff:
  each extra agent hop adds latency, so it's only worth doing where it doesn't
  slow the customer's reply (e.g. the follow-up agent runs in the background, off
  the live conversation).
- **Legal conflict-check (V2)** — for law firms: before taking on a matter, verify
  the firm doesn't already represent the opposing party. It's a professional-ethics
  requirement, and needs dedicated conflict fields + a check step.

## 10. V1 requirements (P0 = must ship, P1 = nice-to-have)

| Area | Requirement | Priority |
|---|---|---|
| Inbox | Unified conversation list across chat/SMS/phone-summaries/missed-calls | P0 |
| Inbox | Human takeover with one click | P0 |
| Inbox | Owner quick-reply | P0 |
| Lead | Create / update lead from any conversation | P0 |
| Lead | Stages: New → Qualified → Booked | P0 |
| Booking | List bookings with sync state | P0 |
| Booking | Create from lead | P0 |
| Booking | Edit status, cancel (soft), reassign provider | P0 |
| Booking | Reschedule (update time in-place; owner updates lead stage manually) | P0 |
| Booking | Booking detail page — view full details, change status, update linked lead stage | P0 |
| Booking | Two-way sync with Google Calendar | P0 |
| Follow-up | Due / overdue / scheduled queue in dashboard | P0 |
| Follow-up | Missed-call recovery: SMS within 60s, created by missed-call webhook | P0 |
| Follow-up | Quote follow-up: 3-step sequence (24h / 72h / 7d) created when lead is unbooked | P0 |
| Follow-up | Appointment reminder: SMS 24h before booking start, created on booking creation | P0 |
| Follow-up | Review request: SMS 24h after booking completion, created on booking status → completed | P0 |
| Follow-up | Owner can dismiss any pending follow-up before it fires; system auto-dismisses on lead.stage → booked (no approval gate in V1) | P0 |
| Knowledge | Shared business knowledge base with RAG (pgvector cosine similarity, top-5 chunks) | P0 — **Implemented** |
| Knowledge | Upload PDF / paste text / crawl URL → chunked + embedded → indexed | P0 — **Implemented** |
| Knowledge | Settings UI: source list with status chips (indexed ✓ / pending ⏳ / crawling 🕷 / failed ✗), chunk count, delete; live status polling every 3 s while pending | P0 — **Implemented** |
| Knowledge | Editable name for all source types; editable content for text, URL, and PDF sources (re-index on save) | V1 — **Implemented** |
| Knowledge | URL crawl modes: Exact URL, All pages with this path (BFS), All pages in domain (BFS); per-page crawl limit | V1 — **Implemented** |
| Knowledge | URL discovery preview: discover pages, select/deselect with checkboxes, index selected pages | V1 — **Implemented** |
| Knowledge | Each crawled page is an independent knowledge source: viewable, editable, re-crawlable, deletable | V1 — **Implemented** |
| Settings | Service catalog with duration + intake questions | P0 |
| Settings | Trust / fallback policy (when AI is unsure: ask clarifying Q, hand off, or refuse) | P0 |
| Reporting | Weekly recovered-revenue email | P0 |
| Reporting | Daily KPIs on Overview tab | P1 |
| Settings | Team / resource availability | P1 |

## 11. Trust and fallback (this is the V1 feature most prior drafts under-specified)

The product touches real customer bookings. A single wrong booking can end a pilot. So:

- **Confidence-based escalation.** When RAG retrieval confidence is low, or intake fields are ambiguous, the agent asks a clarifying question instead of guessing.
- **Conservative booking rules.** Don't book if: required intake fields are missing, requested service is not in catalog, or proposed slot has any calendar overlap.
- **Booking mode is per-business, with four levels.** Many target businesses already manage scheduling in their own CRM, so the owner picks how much the AI does from Settings → **Appointment Booking**. New businesses default to the most conservative level and step up as they trust the system — the natural upsell ladder:
  1. **No booking** (default) — the AI just takes the request (name, phone, service) and the team follows up. It never asks for a time or offers slots.
  2. **Capture preferred time** — the AI also collects a *preferred time window* (in the customer's own words), saves it to a lead, and tells the customer the business will follow up. Still no specific slots or calendar events.
  3. **Text a booking link** — when the caller wants to book, the AI's primary action is to text them the owner's own scheduling link (Calendly, their site, etc.) so they self-schedule. Useful precisely when there's no calendar wired up.
  4. **Book on a calendar** — the AI offers real slots and books them on the built-in scheduler, optionally synced to Google Calendar.
- **Auto-book on a calendar, owner-notified.** In the calendar mode, Avansa auto-books when intake is complete and a valid slot is available. The owner receives an SMS notification within 30 seconds of every booking with full details (notification path is the V1.1 milestone; today's UI surfaces every new lead/booking in the dashboard). An optional owner-approval mode is available in Settings for pilots that want explicit control during onboarding (V1.1: SMS-reply-to-cancel undo within 10 minutes).
- **Reschedule/cancel in the non-calendar modes.** When a customer asks to change or cancel an appointment in a business that isn't on the calendar mode, the AI calls `update_lead_change_request` — updates the existing lead with the new preferred time + a flag (`change_request` or `cancellation_request`), or creates a new tagged lead if no prior record exists. The lead surfaces in the dashboard with a colored badge so the owner can act on it; the AI never claims the change is made.
- **Full audit trail.** Every tool call, every booking decision, every external sync logged. Owner can replay any conversation.
- **Human takeover.** One-click hand-off; conversation continues with owner typing live; agent stops. (Web chat: shipped 2026-11-08, from the Inbox or the alert's claim page.)
- **Escalation to a person** (`docs/plans/escalation.md`). Two kinds: a *callback request* (upset, out of scope, asks for a person) and an *emergency*, detected from symptoms in the customer's own words using an owner-editable list per business (industry defaults), confirmed with one question, with fixed safety words read verbatim (never improvised). The AI never promises a callback time.
- **The team, not one phone.** Alerts go at once to an ordered alert list (text and/or email per person; texts only after the person replies YES). Each alert carries the person's own claim link; the first to claim it owns it and the others are told. Unclaimed after 10 minutes: one re-alert. After hours, a non-emergency is emailed now and texted at opening; emergencies always text now. A text that can't reach anyone falls back to email.
- **Live transfer** (off by default, per business, two settings: emergencies off / after hours / any time; a request for a person off / after hours). On a phone emergency or a request for a person, when its setting allows, the AI rings the people who take live calls, in order, up to three, 15 seconds each, with call screening ("press 1"); if nobody takes it, the caller is told the team was alerted and the urgent alert goes out.

## 11b. Knowledge Base / RAG — implementation detail

**Status: V1 shipped.**

### What it does

The knowledge base lets business owners feed business-specific information to the AI agent, so it can answer questions that aren't derivable from the service catalog or calendar alone (pricing edge cases, FAQs, insurance policies, service area rules, etc.).

### Source ingestion

Three input types, all ending in the same chunked-and-embedded storage:

| Input type | How content is retrieved |
|---|---|
| `text` | Owner pastes raw text directly in the dashboard |
| `url` | Server fetches the URL via `httpx`, strips HTML tags via `html2text`, stores plain text |
| `pdf` | Owner uploads a PDF file; server extracts text via `pdfplumber` |

Text is split into ~500-character chunks with 50-character overlap, preferring to break at paragraph boundaries (`\n\n`) > sentence ends (`. `) > word boundaries (` `). Each chunk is embedded with OpenAI `text-embedding-3-small` (1536 dims) and stored as a pgvector column. If `OPENAI_API_KEY` is not set, chunks are stored without embeddings (graceful degradation — search still works via keyword fallback).

Ingestion runs as a FastAPI `BackgroundTask` so the POST endpoint returns immediately with `status: "pending"`. The UI polls `GET /api/v1/knowledge/{id}` every 3 seconds until status flips to `indexed` or `failed`.

### Retrieval (RAG)

When the AI agent needs to answer a question, the `search_knowledge` tool:
1. Embeds the query with the same model
2. Runs cosine similarity against all chunks for the current business
3. Returns the top 5 chunks above a 0.75 similarity threshold
4. Injects them into the LLM context as "Relevant business knowledge"

### API

```
GET    /api/v1/knowledge               — list sources with chunk_count
POST   /api/v1/knowledge               — create source; crawl_mode=exact|path|domain
GET    /api/v1/knowledge/{id}          — source detail + status (for polling)
PATCH  /api/v1/knowledge/{id}          — edit name (no re-index) or content (re-index)
DELETE /api/v1/knowledge/{id}          — delete source + cascade chunks + vectors

POST   /api/v1/knowledge/discover      — BFS-discover URLs, return list without creating sources
POST   /api/v1/knowledge/crawl-batch   — create + index a list of selected URLs
```

### URL crawl modes

| Mode | Behavior |
|---|---|
| `exact` (default) | Fetch and index exactly the one URL given |
| `path` | BFS-crawl all pages whose path starts with the seed URL's path prefix |
| `domain` | BFS-crawl all pages in the seed URL's domain |

For `path` and `domain`, the POST creates a placeholder source (`status="crawling"`) then runs `crawl_and_create_sources` as a background task: discovers pages, creates one `KnowledgeSource` row per page with its own name, URL, extracted text, and status, then deletes the placeholder. The UI polls every 3 seconds until all sources resolve.

### Editing sources

- **Name**: editable for all types; saving name-only does NOT re-index (chunks preserved).
- **Text content**: editable in the expanded row; saving re-indexes the source.
- **URL sources**: two save actions — "Save & Re-index" (commits edited crawled text as-is) and "Re-crawl URL" (clears cached content, re-fetches the URL, re-indexes fresh).
- **PDF sources**: extracted text is editable; to replace the PDF, delete and re-upload.

### Settings UI

Settings → Knowledge tab:
- Source list: name + URL hint, type badge (URL / Text / PDF), status chip (✓ indexed / ⏳ indexing / 🕷 crawling / ✗ failed), chunk count, delete button
- Expanded row (click any row): editable name, editable content textarea, and type-specific actions
- **Add URL flow (multi-step)**:
  1. Enter URL + choose crawl scope (Exact / Path / Domain) + page limit
  2. For path/domain: "Discover pages" → list of discovered URLs with checkboxes and titles
  3. Select/deselect pages → "Index N pages" creates one source per selected URL
- **Add text**: name + textarea, "Save & Index"
- **Add PDF**: name + file picker, text extracted on upload
- Live polling: while any source is pending or crawling, the list auto-refreshes every 3 seconds

### Pricing priority

Service catalog data (structured: name, duration, price range) always takes precedence over knowledge base content when the AI answers pricing questions. The knowledge base is for unstructured Q&A (FAQs, policies, service area rules, etc.).

## 12. Data objects (high level)

Customer, Lead, Conversation, Message, Booking, FollowUp, ServiceCatalogItem, Provider, ProviderAvailability, Agent, KnowledgeSource, KnowledgeChunk, ToolLog. Full schema in `ARCHITECTURE.md`.

## 13. Success metrics

| Metric | Target by end of pilot (Week 4) |
|---|---|
| First-response time (chat/SMS) | < 10 seconds median |
| Missed-call recovery rate | > 30% of missed calls book or schedule callback |
| Booking conversion (qualified lead → booked) | > 40% |
| Sync error rate | < 1% |
| Auto-book accuracy (bookings not cancelled within 24h of creation) | > > 95% |
| Recovered revenue surfaced to owner weekly | $1,000+ in pilot week 4 |
| Urgent escalations claimed within 15 minutes (business hours) | > 90%; none still unclaimed after 1 hour |

## 14. Risks and mitigations

| Risk | Mitigation |
|---|---|
| GoHighLevel / Yelp / Avoca have AI receptionist features | Differentiate on integration depth, vertical setup speed, and owner-facing ROI reporting. Compete on the gap incumbents create: SMB owners who won't migrate platforms. |
| One wrong booking ends a pilot | Owner-approval mode default; conservative booking rules; confidence thresholds |
| Vertical compliance (HIPAA, legal) | Start outside regulated verticals; add compliance mode later |
| Voice AI quality on edge accents / phone noise | Vapi has good defaults; fall back to human or SMS on transcription confidence < threshold |
| SMB churn | Weekly recovered-revenue report makes value visible; in-product cancellation friction is intentional |

## 15. Pricing (V1 hypothesis)

| Tier | Price | What's included |
|---|---|---|
| Pilot | $0 for 30 days | Full product, white-glove setup, weekly check-in |
| Starter | $199/mo | Chat + Google Calendar + missed-call SMS recovery, single location |
| Standard | $399/mo | Above + AI phone answering (Vapi), priority support |
| Pro | $799/mo | Above + custom intake flows, multi-location, integrations with vertical systems (Housecall Pro / ServiceTitan when built) |

ROI framing on every pricing page: "One recovered $400 service call pays for Avansa for the month."

## 16. GTM (first 30 days post-launch)

- Cold-call 100 home service businesses in greater Seattle (David's geography)
- Target 10 pilot signups
- Convert 3–5 to paid by Day 60
- LinkedIn outreach to home service operators in HVAC / plumbing / electrical
- Apply for Service Provider directories (Angi, Yelp listings) to scrape lead patterns
- One detailed case study from first pilot, used as social proof for next cohort

## 17. Open questions (defer until customer conversations land)

1. Vertical depth vs. breadth on landing page: stay "home services" or say "service businesses"? (Currently: messaging says "service businesses," initial pilots are home services. Acceptable.)
2. Pricing surface: list publicly or "contact us"? (Recommendation: list publicly — service business owners hate hidden pricing.)
3. Approval mode default: stay on for full pilot, or flip after 14 days? (Recommendation: stay on for full 30-day pilot, then offer to flip.)

---

## 18. Non-goals — restated for clarity

Avansa is **not** a CRM replacement: a contact list over the customers the front office already handles is fine (2026-11-16), but no pipelines, tags, custom fields or automations. Not a website builder. Not an SEO product. Not a payment processor. Not a marketing automation platform: one-off email campaigns that bring past customers back to book are in scope, journeys, newsletters and marketing texts are not. Not GoHighLevel. We will say "no" to scope creep from these adjacencies until the front-office wedge is dominant.
