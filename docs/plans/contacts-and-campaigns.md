# Plan: Contacts and customer email campaigns

**Status: planned 2026-11-16, nothing built yet.** Designed with David over
2026-11-15/16. The decisions below are Claude's recommendations, which David
accepted ("go with your rec"); he can override any of them.

**How this runs:** stop for David's review after **M1, M3 and M4** (owner-facing
UX: the list, the Won/Lost tap, the import flow). M2, M5 and M6 run straight
through once tests pass.

This plan folds in three backlog items, which now point here:
- #30 "Customers tab / lighter CRM surface" (prospect ask, 2026-09-28)
- "Customer list the owner can view and edit" (2026-10-01)
- "Customer campaigns: reminders and reactivation" (2026-10-01; expands #29)

## Why

- **Owners keep asking** to see all their customers in one place, not only
  as leads and bookings reached through a conversation.
- **The AI gets better.** A returning caller can be greeted by name, with
  their address and past jobs known.
- **Owners need to fix data.** Today only the AI's `update_customer_contact`
  tool can change a customer; a misheard name can't be corrected by hand.
- **Campaigns turn Avansa from cost savings into revenue.** Missed-call
  recovery saves jobs; bringing past customers back books new ones. The AI
  answering replies and booking is what a generic email tool can't do.

## Scope line (PRD §9 and §18, reworded 2026-11-16)

In: a contact list over the existing `Customer` model, derived statuses,
lead outcomes, CSV import, and one-off email campaigns whose replies the AI
handles.

Out, still: pipelines, tags, custom fields, drip sequences or automations,
newsletters, a journey builder, lead scoring, and **marketing texts** (SMS
campaigns need written consent and a separate carrier registration; revisit
only with double opt-in, see "Consent rules").

Tags are the first thing owners will ask for to "pick certain contacts."
Answer with filters (service, last job, status) instead.

## What a contact is

Two questions, and the owner answers neither by hand.

**1. Is this a real contact at all?** When a conversation ends, the AI tags
it with a caller type: `prospect`, `existing_customer`, `vendor_solicitor`,
`spam`, `wrong_number` or `other`. Only `prospect` and `existing_customer`
make someone show up in Contacts. The others go to a **Filtered** view, one
click to restore; nothing is deleted. Why it matters: Invoca's 2026
home-services benchmark found only ~38% of answered calls are leads.

**2. Where are they in their lifecycle?** Derived, never set by hand:

| Status | Rule |
|---|---|
| **Prospect** | Has a lead, no completed job |
| **Customer** | At least one completed booking, **or** a lead the owner marked Won, **or** a conversation tagged `existing_customer` |

No "Lapsed" status: nothing in this plan acts on it, and a sortable
**Last job** column covers "who haven't we seen in a while." Add it back as a
filter if campaigns need it.

**Why three signals for Customer:** in `none`, `preferred_time` and
`booking_link` modes the job never touches our calendar, and nothing sets
`Booking.status = "completed"` automatically even in `calendar` mode. A job
sync from Jobber/Housecall Pro would be the full fix; it's a separate
integration, not in this plan.

**Someone who got a quote but didn't hire** is a Prospect whose lead is
marked Lost (M3). That's a lead outcome, not a kind of contact.

## Milestones

### M1 — Contacts page (checkpoint)

- `GET /api/v1/contacts` (search, status filter, sort by last contact or
  last job) and `GET /api/v1/contacts/{id}` (the contact plus their
  conversations, leads and bookings). Built over the existing `customers`
  table; no new contact table.
- `PATCH /api/v1/contacts/{id}`: owner edits name, phone, email, address.
- "Contacts" in the left nav; list page and detail page.
- **Status** is computed in the query from leads and bookings (M2 and M3 add
  their signals when they land).
- **Phone edits** are allowed with a warning. A standing SMS opt-out stays
  on the old number, because carriers enforce opt-outs on the number pair
  (`SmsOptOut`); the edit never moves or drops it.
- **Audit:** every edit is logged with who made it, owner or AI (PRD §11).
- **Tenant isolation:** every query filters by `business_id`, with tests that
  one business can't read or edit another's contacts.
- Done when: the owner can find, open and fix any customer the AI has met.

### M2 — Caller-type tagging

- At conversation end (where the summary is written), the AI also returns
  the caller type. Stored on the conversation.
- Contacts hides people whose only conversations are non-contact types;
  the Filtered view lists them with a "This is a real contact" restore.
- `existing_customer` feeds the Customer status.
- This is a prompt change: add eval cases (spam call, vendor pitch, wrong
  number, returning customer) to the golden set before merging.
- Done when: robocalls and sales pitches no longer clutter Contacts.

### M3 — Lead outcomes: Won / Lost (checkpoint)

- Add a lead outcome: `won` or `lost`, with a lost reason: price, went with
  someone else, just wanted an estimate, no response, other.
- One tap on the lead page and the leads list.
- Won feeds the Customer status. Lost leads show on the contact as
  "estimate, didn't proceed."
- Feeds the recovered-revenue report with real conversion numbers, and a
  "lost estimates" list for follow-ups.
- Migration: hold the PR for review (Railway runs migrations on deploy).
- Done when: the owner can record what happened after the AI took the lead.

### M4 — CSV import and duplicate matching (checkpoint)

- Upload a `.csv`, map columns (name, phone, email, address), preview, import.
- **Duplicate matching** at import: same normalized phone or same lowercased
  email as an existing contact updates that contact instead of creating a
  second one. The preview shows "N new, M matched, K skipped (no phone or
  email)."
- A manual **Merge** button on the contact page for the duplicates matching
  misses (a call from one number, a chat with no number).
- Each contact records where it came from: `source = import | conversation
  | owner`, plus the import batch, so consent rules can be enforced per
  contact.
- The owner must tick the import confirmation (wording below) before the
  upload runs.
- Done when: an owner's existing customer list is in Avansa without
  duplicating anyone the AI already met.

### M5 — Email sending (the channel campaigns need)

**Provider: Resend (decided 2026-11-16).** Not a new dependency: the Front
Office already sends owner alerts through it (`app/services/email.py`, raw
httpx, no SDK, its own Resend team apart from the assistant's). The Avansa
assistant (`~/code/avansa-assistant`) already runs the receiving and
delivery-event pieces on Resend; M5 copies those patterns rather than
inventing new ones:

| Need | Assistant code to mirror | Here |
|---|---|---|
| Webhook authenticity | `email.webhook_signature_valid` (Svix signature + age check); the endpoint answers 503 while its secret is unset | Same, for both webhooks below |
| Replies reach the AI | `POST /assistant/email/inbound`: Resend `email.received`, fetch the email, drop it unless DKIM or DMARC passed (`forwarded.py`), handle in a background task | `POST /api/v1/email/inbound` opens or continues a conversation (source `email`) for the business the reply address names |
| Retried webhooks | `ForwardedEmail.resend_email_id` unique key, so a retry isn't handled twice | Same key on the inbound message |
| Bounces and complaints | `POST /assistant/email/events` (bounced / suppressed / failed) | Also `email.complained`: a bounce or complaint adds the address to the unsubscribe ledger and counts toward the 0.3% pause |
| Setup runbook | `docs/OPERATIONS.md` (DNS records, webhook steps, "when an email doesn't arrive") | Same style in `docs/OPERATIONS.md` |

- **Send with Resend's `/emails` (and batch) API, not Broadcasts.** Broadcasts
  only send to contacts stored in Resend's Audiences, which would make Resend
  a second copy of our contact list and unsubscribes, across every tenant.
  Contacts and the unsubscribe ledger stay in our database (one source of
  truth); we add the visible unsubscribe link and the `List-Unsubscribe` /
  `List-Unsubscribe-Post` headers ourselves, which Resend requires for
  `/emails` sends. Cost: each recipient counts against Resend's
  transactional email quota; check the plan tier before the first campaign.
- **Sending domain: one shared Avansa subdomain just for campaigns**, separate
  from `business.avansa.ai` (owner alerts). The sender name is the business
  ("Mike's HVAC"). A separate subdomain keeps campaign complaints from
  hurting delivery of escalation alerts, which are a PRD §11 trust promise.
  Per-business domains (better deliverability, but DNS work for each owner)
  can come later as an upgrade. The exact subdomain is picked at setup; note
  the assistant's `in.avansa.ai` and `mail.avansa.ai` were removed from
  Resend before, so check what's free.
- **Reply-to is our receiving address, not the owner's inbox**, with a
  per-business token in it (e.g. `reply+<token>@...`), so a reply reaches the
  AI and the right business. The owner sees the thread in the Inbox and gets
  the usual alerts.
- An **email unsubscribe ledger**, per business, checked on every send, the
  way `send_sms` checks `SmsOptOut`.
- This pulls part of backlog #27 (email channel) forward; PRD §9 is
  reworded to match.
- Done when: a test email sends from a business, a reply reaches the AI,
  and an unsubscribe blocks the next send.

### M6 — Email campaigns

- The owner picks contacts with filters (status, service, last job, source)
  and writes one email; the AI can draft it. Preview, send.
- No schedules, sequences or automations: one send at a time.
- Replies land in the Inbox and the AI answers and can book, using the
  business's booking mode as usual.
- Guardrails from "Consent rules" below are enforced in code, not left to
  the owner.
- Done when: an owner sends a tune-up campaign to past customers and a reply
  becomes a booked job or lead.

## Consent rules

David chose to skip a legal review (2026-11-16). These rules follow
CAN-SPAM (email), the TCPA and CTIA rules (texts), Gmail/Yahoo bulk-sender
requirements, and the strictest state laws (e.g. Florida's quiet hours).
Because there's no lawyer, the design stays conservative.

| Rule | Why |
|---|---|
| **Imported contacts get email only, ever**, unless they opt in to texts themselves | Marketing texts without prior express written consent carry $500–$1,500 per text under the TCPA |
| **No marketing texts in this plan** | Also needs a separate 10DLC marketing campaign, and the shared Twilio number carries every tenant's reputation |
| Sender is the business by name, replies go to the AI (see M5), the business's postal address is in every footer | CAN-SPAM requires a truthful sender and a physical address |
| **No campaign can send until the business has a postal address** on file | It's required in every email |
| One-click unsubscribe link **and** the `List-Unsubscribe` / `List-Unsubscribe-Post` headers; honored immediately, per business | Gmail/Yahoo require one-click; CAN-SPAM allows 10 business days, instant removes the question |
| A reply that says anything like "stop emailing me" unsubscribes them; the AI detects it | Covers opt-outs in any wording |
| At most **1 campaign email per contact per week**, sent **9am–8pm** in the contact's time zone (the business's if unknown) | Deliverability, and the strictest state quiet hours |
| If complaints on a campaign pass **0.3%**, that business's campaign sending pauses automatically | Gmail's spam-rate threshold; one tenant can't damage the sending domain for all |
| Consent and unsubscribes are per business, never shared across Avansa businesses | Each business is its own sender |

### Wording

**Import confirmation** (required checkbox before upload):

> These are people who are customers of [Business] or asked us for service
> or a quote, and I'm allowed to contact them. Avansa will send them email
> only, never marketing texts, unless they sign up for texts themselves.
> Each email includes an unsubscribe link.

**Campaign email footer:**

> You're getting this because you've worked with or contacted [Business].
> [Business] · [street address, city, state ZIP]
> [Unsubscribe] (one click, no login)

**Text opt-in, for later only** (not built in this plan; an unchecked box in
chat or booking, never required):

> Text me reminders and offers from [Business]. Up to 4 msgs/month. Msg &
> data rates may apply. Reply STOP to opt out, HELP for help. Not required
> to book.

For phone callers, a follow-up text where only a YES reply counts:

> [Business]: Reply YES to get reminders and offers by text (up to 4/mo).
> Msg & data rates may apply. Reply STOP to opt out.

## Decisions made

| Item | Pick | Why |
|---|---|---|
| Nav label | **Contacts** | It holds prospects too |
| Statuses | Prospect / Customer only | Lapsed has no consumer yet |
| Spam and vendors | Hidden in Filtered, restorable | A wrong tag can be undone |
| Phone edit | Allowed with a warning; opt-out stays on the old number | Carriers key opt-outs on the number |
| Duplicates | Matched at import; manual merge in M4 | Import is where they appear |
| Campaign channel | Email only | Consent; see above |
| Legal review | Skipped (David, 2026-11-16) | Conservative rules above instead |
| Run mode | Checkpoints after M1, M3, M4 | Those are the owner-facing UX |
| Email provider | Resend, `/emails` API | Already used for owner alerts; contacts and unsubscribes stay in our DB |
| Sending domain | Shared campaign subdomain, separate from alerts | No owner DNS work; protects alert delivery |

## Open decisions

None. The email provider (Resend) and sending domain (a shared campaign
subdomain) were decided 2026-11-16; see M5.

## Follow-ups recorded elsewhere

- Terms should state that the business is the sender and responsible for
  campaign content. `web/landing/terms.html` is on the "Must not change"
  list in `tasks/home-page.md` (Google and Twilio have it on file), so it's
  in BACKLOG rather than edited here.
- Job sync from Jobber/Housecall Pro to mark jobs completed: not planned.
