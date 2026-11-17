# Plan: Contacts and customer email campaigns

**Status: planned 2026-11-16, nothing built yet.** Designed with David over
2026-11-15/16, reviewed three times against the code and industry practice on
2026-11-16. The decisions below are Claude's recommendations, which David
accepted ("go with your rec"); he can override any of them.

**Build status:** all six milestones built and shipped 2026-11-16. Customer email
(M5) and campaigns (M6) are off in prod until the Resend domain and webhooks
are set up: docs/OPERATIONS.md §9. Returning-caller recognition (M2) is
deferred to BACKLOG. (M2 without returning-caller
recognition, deferred to BACKLOG) (see "Decisions made while building").
David chose a full run on 2026-11-16: every milestone merges once tests and
CI pass, no checkpoints.

**How this runs (original plan, superseded by the full run):** stop for David's review after **M1, M3 and M4** (owner-facing
UX: the list, the outcome taps, the import flow). M2, M5 and M6 run straight
through once tests pass, except that any PR with a migration or a prompt
change is held for review as usual (named in each milestone).

This plan folds in three backlog items, which now point here:
- #30 "Customers tab / lighter CRM surface" (prospect ask, 2026-09-28)
- "Customer list the owner can view and edit" (2026-10-01)
- "Customer campaigns: reminders and reactivation" (2026-10-01; expands #29)

## Why

- **Owners keep asking** to see all their customers in one place, not only
  as leads and bookings reached through a conversation.
- **The AI gets better.** A returning caller can be greeted by name, with
  their address and past jobs known (M2; the AI does not do this today).
- **Owners need to fix data.** Today only the AI's `update_customer_contact`
  tool can change a customer; a misheard name can't be corrected by hand.
- **Unsold estimates are where the money is.** ServiceTitan's own playbook
  centers follow-up on estimates that weren't sold, cleared daily and
  followed up after 48 hours. Owners can't follow up on what isn't recorded,
  so the Quoted stage (M3) matters more than it looks.
- **Campaigns turn Avansa from cost savings into revenue.** Missed-call
  recovery saves jobs; bringing past customers back books new ones. The AI
  answering replies and booking is what a generic email tool can't do.

## Scope line (PRD §9 and §18, reworded 2026-11-16)

In: a contact list over the existing `Customer` model, derived stages, lead
outcomes, CSV import, and one-off email campaigns whose replies the AI
handles.

Out, still: pipelines, tags, custom fields, drip sequences or automations,
newsletters, a journey builder, lead scoring, **marketing texts** (SMS
campaigns need written consent and a separate carrier registration; revisit
only with double opt-in, see "Consent rules"), and **a property/location
layer** (one address per contact; landlords and multi-property customers are
what field-service tools like ServiceTitan model with separate location
records, and that's their job, not ours).

Tags are the first thing owners will ask for to "pick certain contacts."
Answer with filters (stage, service, last job, source) instead.

## What a contact is

Four categories. All are filled in automatically or by one owner tap; the
owner never maintains a pipeline.

### 1. Stage: how far their latest request got

One pill per row in the list.

| Stage | Meaning | Set by |
|---|---|---|
| **Contacted** | Talked to us, never asked for service | Automatic: conversations but no lead, ever |
| **Lead** | Asked for service, nothing scheduled | Automatic: an open lead |
| **Booked** | A visit or job is scheduled | Automatic from a booking in `calendar` mode; otherwise the owner taps it |
| **Quoted** | Got an estimate, hasn't decided | Owner taps it (optional: a repair fixed on the spot skips it) |
| **Completed** | The work was done | Automatic from a completed booking, or the owner taps it |
| **Lost** | Didn't go ahead | Owner taps it and picks a reason |

"Completed" rather than "Job done" so it reads right for a dental cleaning
or a massage too (vertical-neutral).

**Exact rules:**
- The stage comes from the contact's **most recent lead**. Contacted only
  means they have never had a lead; a past customer who calls with a
  question keeps their last stage.
- Stored on the lead by extending `Lead.stage` (today `new | qualified |
  booked`) with `quoted | completed | lost`, plus a `lost_reason`. `new`
  and `qualified` both show as **Lead**. One field, so the Leads page and
  Contacts can't disagree.
- A booking cancelled or marked no-show moves its lead back to **Lead**.
- Marking a lead Completed also marks its booking completed, and marking a
  booking completed marks its lead Completed, so the two never disagree.
- Taps don't trigger any message to the customer. Review requests and quote
  follow-up texts exist only as follow-up kinds today (nothing creates them
  automatically), and automatic texts to customers stay out of this plan.

**Why owner taps:** in `none`, `preferred_time` and `booking_link` modes the
job never touches our calendar, and nothing sets `Booking.status =
"completed"` automatically even in `calendar` mode. Without taps, most
contacts would never move past Lead. A job sync from Jobber/Housecall Pro
would be the full fix; it's a separate integration, not in this plan.

### 2. Badge: Customer

Shown when the person has ever had a Completed request, or told the AI "you
were out here before" (M2). It stays when their latest request is a new
Lead, so a returning customer with a new problem shows both. One badge only:
"VIP" or "Repeat" badges would be tags again.

No "Lapsed" status: nothing in this plan acts on it, and a sortable
**Last job** column covers "who haven't we seen in a while."

### 3. Filtered: not real contacts

Kept out of the list and the stage counts, in a **Filtered** view with a
one-click "This is a real contact" restore. Nothing is deleted.

- **Spam / robocall**
- **Vendor or salesperson** (SEO pitches, suppliers)
- **Wrong number**
- **Job seeker** ("are you hiring?"), common in home services

**When the AI isn't sure, the person stays in the list as Contacted.**
Showing a questionable caller is better than hiding a real customer. Why the
filter matters: Invoca's 2026 home-services benchmark found only ~38% of
answered calls are leads.

### 4. Lost reasons (one tap when marking Lost)

Price · Went with someone else · Just wanted an estimate · Decided not to do
it (timing, sold the house, fixed it themselves) · Never responded ·
Outside our area or a service we don't offer · Other (optional note).

These feed follow-ups and the recovered-revenue numbers, and M6 filters on
them (e.g. "Price" losses for a seasonal offer).

## Milestones

### M1 — Contacts page (checkpoint; migration, hold PR)

- **Every real conversation gets a contact.** Today a `Customer` row is only
  created by the lead tools (`lead_tools.py`), so someone who called and
  asked a question, a Contacted person, has no row. M1 links a conversation
  to a contact as soon as we know a phone number (caller ID or SMS) or a
  name, using the same phone + compatible-name matching `lead_tools` already
  uses. Web chats with neither stay contact-less.
- **M1 and M2 go out to owners together.** Once every call makes a contact,
  robocalls show up as Contacted until M2 filters them. M1 can merge and be
  reviewed on its own, but the nav link stays hidden (a setting, off by
  default) until M2 is live.
- **Delete a contact** (owner-only), for "please delete my information"
  requests: removes the contact and their conversations, leads and bookings.
  SMS opt-outs and email unsubscribes are keyed on the number or address,
  not the contact, so they survive the delete and the person is never
  texted or emailed again by mistake. Confirm before deleting; logged.
  **Blocked while the contact has an upcoming booking**: the owner cancels
  it first, so a technician isn't sent to a job that vanished and no Google
  Calendar event is left behind.
- `GET /api/v1/contacts` (search; stage, Customer and source filters with
  counts; sort by last contact or last job) and `GET /api/v1/contacts/{id}`
  (the contact plus their conversations, leads and bookings). Built over the
  existing `customers` table; no new contact table.
- `PATCH /api/v1/contacts/{id}`: owner edits name, phone, email, address.
- "Contacts" in the left nav; list page (stage pill, Customer badge, latest
  request, last contact, stage chips with counts) and detail page.
- **Stage** is computed in the query from leads and bookings; M2 and M3 add
  their signals when they land.
- **Transcripts are purged after 7 days** (ARCHITECTURE §11), so the detail
  page shows each conversation's summary and outcome, and the transcript
  only while it exists.
- **Phone edits** are allowed with a warning. A standing SMS opt-out stays
  on the old number, because carriers enforce opt-outs on the number pair
  (`SmsOptOut`); the edit never moves or drops it. The warning also says
  future calls from the old number won't match this contact.
- **Edit history** (PRD §11): there's no audit table today (`tool_logs` only
  covers AI tool calls), so M1 adds a small `contact_edits` table: who
  (owner user or the AI), when, field, old and new value. Shown on the
  detail page. The AI's `update_customer_contact` tool writes to it too, so
  owner and AI edits sit in one history.
- **Who can see it:** owners and staff can view and edit contacts; import
  (M4) and campaigns (M6) are owner-only (`users.role`).
- **Tenant isolation:** every query filters by `business_id`, with tests that
  one business can't read or edit another's contacts.
- Done when: the owner can find, open and fix anyone the AI has talked to.

### M2 — Caller types and returning-caller recognition (migration and prompt changes; hold PR)

- **Caller type per conversation:** `prospect`, `existing_customer`, `spam`,
  `vendor`, `wrong_number`, `job_seeker`, or `unsure`. Scored at the end of
  every conversation by piggybacking on the existing per-conversation
  sentiment pass (`app/agents/sentiment.py`). Not on the lead summary:
  summaries only exist for conversations with a lead, and spam calls never
  have one. **Calls** are scored at Vapi end-of-call, as sentiment is today.
  **Chats and texts** are only scored today when someone opens the
  conversation (`conversations.py`), so an unopened spam chat would never be
  tagged. M2 adds a scheduler job (`scheduled_tasks`) that scores a chat or
  text thread 30 minutes after its last message, rescheduled on each new
  message. Stored in a real
  column, not `state_json`, because the list filters on it.
- A contact is Filtered only when **all** their conversations are spam,
  vendor, wrong number or job seeker; `unsure` counts as real.
- `existing_customer` sets the Customer badge.
- **Returning-caller recognition:** when a call or text comes from a known
  contact's number, the AI gets their name and last request, so it can say
  "Hi Sarah, is this about the AC we looked at last month?" and skip asking
  for details it has. Only on an exact phone match with one contact; with
  several contacts on one number (a household), it confirms who's calling
  first. The AI never reads out an address or past job before the caller
  confirms who they are. For calls, the context goes in through the
  `assistant-request` webhook that already renders each call's assistant
  (`api/v1/vapi.py`), so the lookup must stay one indexed query to keep
  call pickup fast.
- Both parts change the prompt: add eval cases (spam call, vendor pitch,
  wrong number, job seeker, returning customer, household number) to the
  golden set, and redeploy every live Vapi assistant on merge.
- Done when: robocalls and pitches no longer clutter Contacts, and a
  returning caller is greeted by name.

### M3 — Lead outcomes: Booked / Quoted / Completed / Lost (checkpoint; migration, hold PR)

- One-tap buttons on the lead page and the leads list. Lost asks for a
  reason (the list above).
- The owner can change a tap (a mis-tap, or a Lost quote they won after
  all). A Lost customer who calls back about something new gets a new lead,
  so the old outcome stays on record.
- **Quoted, no decision for 2+ days** gets its own filter, the follow-up
  list ServiceTitan's playbook says to clear daily. The owner follows up
  themselves; automatic quote follow-up texts (PRD §8.5, 24h/72h/7d) aren't
  built and stay out of this plan, because they're texts to customers.
- Feeds conversion numbers (leads → completed) into the Overview and the
  recovered-revenue report.
- Done when: the owner can record what happened after the AI took the lead,
  and see which quotes are waiting.

### M4 — CSV import and duplicates (checkpoint; migration, hold PR)

- Upload a `.csv`, map columns (name, phone, email, address, optional last
  service date), preview, import. Phones normalized to E.164. Up to 10,000
  rows per file; rows that repeat inside the file itself are matched with
  the same rules as below.
- **Matching rules**, conservative because one phone often belongs to a
  household (the AI already lets several people share a number):
  - **Same email** (lowercased): the same person; update the existing
    contact.
  - **Same phone and a compatible name** (the rule `lead_tools` uses): the
    same person; update.
  - **Same phone, different name**: not merged; shown in the preview as
    "possible duplicate" for the owner to decide.
  - Updates fill empty fields only; they never overwrite a value the owner
    or the AI already set.
  - The preview shows "N new, M matched, K need a look, J skipped (no phone
    or email)."
- **Imported stage:** imported people have no conversation and no lead, so
  no stage pill (Contacted needs a conversation). If the owner confirms "these are past customers" (or the file has a
  last service date), they get the Customer badge and a Last job date.
- **Merge** button on the contact page for duplicates the rules miss. The
  owner picks each field's value (name, phone, email, address) side by side
  rather than "newest wins"; conversations, leads, bookings and edit history
  move to the surviving contact. The phone that isn't kept stops matching
  future calls, and the merge screen says so.
- Each contact records where it came from: `source = conversation | import
  | owner`, plus the import batch and the owner's confirmation (who, when,
  the exact wording), so consent rules can be enforced per contact.
- Owner-only. Tenant-scoped, with isolation tests.
- Done when: an owner's existing customer list is in Avansa without
  duplicating anyone the AI already met or merging two people who share a
  phone.

### M5 — Email sending (the channel campaigns need; prompt change, hold PR)

**Provider: Resend (decided 2026-11-16).** Not a new dependency: the Front
Office already sends owner alerts through it (`app/services/email.py`, raw
httpx, no SDK, its own Resend team apart from the assistant's). The Avansa
assistant (`~/code/avansa-assistant`) already runs the receiving and
delivery-event pieces on Resend; M5 copies those patterns rather than
inventing new ones:

| Need | Assistant code to mirror | Here |
|---|---|---|
| Webhook authenticity | `email.webhook_signature_valid` (Svix signature + age check); the endpoint answers 503 while its secret is unset | Same, for both webhooks below |
| Replies reach the AI | `POST /assistant/email/inbound`: Resend `email.received`, fetch the email, drop it unless DKIM or DMARC passed (`forwarded.py`), handle in a background task | `POST /api/v1/email/inbound` opens or continues a conversation (channel `email`) for the business the reply address names |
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
  AI and the right business. The token is random, not the business id, so
  it can't be guessed to inject mail into another business's Inbox. The AI's
  answer goes out from the same address with proper threading headers
  (`In-Reply-To`, `References`), so it lands in the same thread.
- **The owner approves AI email replies at first** (PRD §11 asks for
  owner-approval mode in a pilot's first 14 days). No business-wide
  approval mode exists in the code today (only per-booking
  `owner_approved_at` and the follow-up approve/dismiss queue), so M5 adds a
  per-business "Approve AI email replies" setting, **on** by default, using
  the follow-up queue's approve/dismiss pattern. The owner turns it off when
  they trust it. The owner sees every thread
  in the Inbox and gets the usual alerts.
- **Email in the prompt:** the agent needs an email branch (no "I'll text
  you," no spoken-style phrasing, sign-off with the business name). Eval
  cases for an email reply before merge.
- An **email unsubscribe ledger**, per business, checked on every campaign
  send, the way `send_sms` checks `SmsOptOut`. It doesn't block the AI
  answering a message the person sent us themselves: someone who
  unsubscribed from offers and then emails a question still gets an answer.
- This pulls part of backlog #27 (email channel) forward; PRD §9 is
  reworded to match.
- Done when: a test email sends from a business, a reply reaches the AI and
  gets a threaded answer, and an unsubscribe blocks the next send.

### M6 — Email campaigns

- Owner-only. The owner picks contacts with filters (stage, Customer badge,
  lost reason, service, last job, source) and writes one email; the AI can
  draft it, and the owner always sees and approves the final text. Preview
  with the recipient count after unsubscribes and limits are applied, then
  send.
- No schedules, sequences or automations: one send at a time. The send
  runs in the background through the scheduler, in Resend batches, so the
  page doesn't wait and the quiet-hours rule can hold the rest for the next
  morning.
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
| Sender is the business by name; replies go to the AI (M5) | CAN-SPAM requires a truthful sender |
| Every campaign email **says it's a promotional message** from the business | CAN-SPAM requires commercial email to be identified as an advertisement unless the recipient opted in |
| **No campaign can send until the business has a postal address** on file. A street address, a USPS PO box, or a private mailbox (e.g. a UPS Store box) all count | CAN-SPAM requires one in every commercial email; the FTC accepts a registered PO box or private mailbox, so a home-based owner never has to publish their home address |
| One-click unsubscribe link **and** the `List-Unsubscribe` / `List-Unsubscribe-Post` headers; honored immediately, per business | Gmail/Yahoo require one-click; CAN-SPAM allows 10 business days, instant removes the question |
| A reply that says anything like "stop emailing me" unsubscribes them; the AI detects it | Covers opt-outs in any wording |
| At most **1 campaign email per contact per week**, sent **9am–8pm in the business's time zone** | Deliverability and the strictest state quiet hours. We don't store a contact's time zone, and customers are local to the business |
| If complaints on a campaign pass **0.3%**, that business's campaign sending pauses automatically | Gmail's spam-rate threshold; one tenant can't damage the sending domain for all |
| Consent and unsubscribes are per business, never shared across Avansa businesses | Each business is its own sender |

### Wording

**Import confirmation** (required checkbox before upload):

> These are people who are customers of [Business] or asked us for service
> or a quote, and I'm allowed to contact them. Avansa will send them email
> only, never marketing texts, unless they sign up for texts themselves.
> Each email includes an unsubscribe link.

**Campaign email footer:**

> This is a promotional email from [Business]. You're getting it because
> you've worked with or contacted us.
> [Business] · [street address or PO box, city, state ZIP]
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
| Stages | Contacted / Lead / Booked / Quoted / Completed / Lost, plus a Customer badge | Mirrors how home-service tools track work (lead → estimate → sold → done) without a pipeline to maintain |
| Lapsed | Not a status; a Last job column instead | Nothing acts on it yet |
| Spam, vendors, wrong numbers, job seekers | Hidden in Filtered, restorable; unsure stays visible | A wrong tag can be undone; never hide a real customer |
| Contacts without a lead | Created from caller ID / SMS number or a captured name | Otherwise Contacted people don't exist |
| Phone edit | Allowed with a warning; opt-out stays on the old number | Carriers key opt-outs on the number |
| Duplicates | Email, or phone + compatible name; phone with a different name needs the owner | Households share phones |
| Merge | Owner picks each field side by side | Survivorship beats "newest wins" |
| Addresses | One per contact, no property layer | That's field-service software's job |
| Stage storage | Extend `Lead.stage`, not a new field | One source of truth for Leads and Contacts |
| Rollout | Contacts nav hidden until M2 is live | Otherwise robocalls fill the list |
| Delete | Owner can delete a contact; opt-outs survive | Honors deletion requests without re-contacting anyone |
| AI email replies | Owner approves at first, setting on by default | PRD §11; no approval mode exists yet |
| Roles | Staff can view and edit contacts; import and campaigns are owner-only | Sending to the whole list is the owner's call |
| Campaign channel | Email only | Consent; see above |
| Legal review | Skipped (David, 2026-11-16) | Conservative rules above instead |
| Run mode | Checkpoints after M1, M3, M4; migration and prompt PRs held | Owner-facing UX, and the standing merge policy |
| Email provider | Resend, `/emails` API | Already used for owner alerts; contacts and unsubscribes stay in our DB |
| Sending domain | Shared campaign subdomain, separate from alerts | No owner DNS work; protects alert delivery |

## Open decisions

None.

## Follow-ups recorded elsewhere

- Terms should state that the business is the sender and responsible for
  campaign content. `web/landing/terms.html` is on the "Must not change"
  list in `tasks/home-page.md` (Google and Twilio have it on file), so it's
  in BACKLOG rather than edited here.
- Job sync from Jobber/Housecall Pro to mark jobs completed: not planned.

## Sources (research, 2026-11-15/16)

- Invoca, 2026 Home Services Benchmarks: https://invoca.com/reports/the-invoca-home-services-lead-conversion-benchmarks-report-2026
- Jobber lead management: https://help.getjobber.com/en/articles/lead-management/
- ServiceTitan follow-ups on unsold estimates: https://help.servicetitan.com/how-to/follow-up-sell-open-estimate and https://www.servicetitan.com/blog/webinar-recap-follow-ups-101-back-2-basics
- ServiceTitan customer and location records: https://help.servicetitan.com/construction/docs/customer-and-location-records-home.md
- Duplicate matching and survivorship: https://www.stacksync.com/blog/eliminating-duplicate-records-when-you-sync-crm-systems-best-practices-for-clean-data
- FTC CAN-SPAM guide (postal address, ad identification): https://www.ftc.gov/business-guidance/resources/can-spam-act-compliance-guide-business
- Resend email types (`/emails` vs Broadcasts, unsubscribe headers): https://resend.com/docs/email-types

## Decisions made while building

David asked for a full overnight run (2026-11-16) and for Claude to decide and
explain. Each entry: the decision, then why.

### M1

- **No nav link yet; it ships with M2.** Instead of a hidden-nav setting, M1
  leaves "Contacts" out of the sidebar (the page works at `/contacts`), and
  M2's PR adds the link once robocalls are filtered. Why: same effect, no
  setting to build and later remove.
- **Contacts need a phone number; a name alone doesn't make one.** Web chats
  that only captured a name stay contact-less (the Inbox still shows the name
  from `conversations.captured_name`). Why: contacts are matched by phone, so
  name-only contacts would pile up as duplicates with nothing to merge on.
- **Calls are linked at end of call** (`link_conversation_to_caller`, called
  from the Vapi end-of-call report) using the existing phone + compatible-name
  matching, with the strict US/E.164 normalizer (`normalize_phone`) so a
  garbled caller ID never creates a contact. A call the lead tools already
  linked is left alone.
- **Staff can edit contacts; only owners delete.** Fixing a misheard name is
  everyday front-office work; deleting someone's whole history isn't.
- **An edit is validated in full before anything changes**, so a bad phone in
  the same save as a name change saves neither.
- **"Last contact" is when their latest conversation started**, not its last
  message, so scoring or tagging a conversation later never reorders the list.
- **Delete is two clicks on the page, not a browser confirm dialog**, and the
  server enforces the upcoming-booking block too.
- **New table `contact_edits` turns on row-level security in its migration**,
  as the Supabase lock-down migration requires of every later table.

### M2

- **Returning-caller recognition is deferred** to BACKLOG ("Greet returning
  callers by name"). The plan assumed the `assistant-request` webhook renders
  each call's assistant, but live numbers point at saved Vapi assistants, so
  there's no per-call hook. Both ways to add one change live call flow (a
  webhook before every answer, or a tool call on every first turn), and that
  shouldn't ship overnight without a test call on a real phone.
- **No receptionist prompt change, so no Vapi redeploy.** Caller types are a
  separate background LLM call after the conversation, like sentiment, not
  part of the live prompt. The receptionist's behavior is untouched.
- **A separate classifier, not a field on the sentiment call.** The sentiment
  module deliberately answers one question; mixing questions onto one prompt
  went badly before (its docstring). One more cheap background call per
  conversation.
- **Conservative prompt, checked live.** It's told that a non-contact label
  hides a person, so a short or vague real caller is `unsure`, never `spam`.
  `tests/test_caller_type_live.py` (7 realistic transcripts, marked live_llm)
  passed against the real model on 2026-11-16.
- **Hidden only when every conversation is a non-contact type and there's no
  lead.** One real conversation, an unclassified one, or any lead keeps them
  visible. "This is a real contact" sets `customers.confirmed_real_at` and
  wins for good.
- **Calls are classified at end of call; web chats 30 minutes after the last
  message** (one pending scheduler task per chat that moves itself if the
  visitor writes again). A conversation where the customer never said
  anything isn't sent to the model and stays unclassified (visible): a hang-up
  might still be a customer worth calling back.
- **Existing conversations aren't backfilled.** They stay unclassified, which
  shows them as real contacts; before M1 only people who left details had
  contacts at all, so there's little old noise to hide. Classification applies
  from this deploy on.
- **The Contacts link is in the sidebar now**, after Leads.

### M3

- **Outcomes stored on `leads.stage`**, extended with quoted / completed /
  lost, plus `stage_changed_at`, `lost_reason`, `lost_note`. One field, so
  the Leads page and Contacts agree.
- **Cancellations are derived, not written back.** Bookings are cancelled
  from four places (the AI's tool, the dashboard, the Google Calendar sync,
  the adapters); hooking each risked missing one. Contacts reads a booked
  lead whose bookings were all cancelled or no-shows as Lead. The Leads page
  still shows the raw stage there, as it did before.
- **Completion is written both ways, in the two places it happens**: the
  owner's Completed tap marks the lead's already-started bookings completed
  (a future booking is a separate visit, so it's left alone), and marking a
  booking completed on the bookings page marks its lead Completed.
- **Taps are on the lead page only**, replacing the old stage dropdown
  ("What happened?": Booked / Quoted / Completed / Lost, Lost asks for a
  reason and an optional note). Not on the leads list: four buttons per row
  would crowd a table owners scan. Easy to add if wanted.
- **"Quotes waiting 2+ days"** is a Contacts chip (shown only when there are
  some) and a "Needs attention" item on the Overview linking to it. The owner
  follows up themselves; no texts are sent.
- **Overview**: a "jobs completed last 30 days" line under Total Leads. The
  Revenue Recovered estimate is unchanged (recovered leads × $450); switching
  it to completed jobs would change a number owners already watch, so that's
  left for a deliberate decision.
- **Last job** is the later of the last completed booking and the last lead
  marked Completed, since most jobs never touch our calendar.

### M4

- **Preview and import are two calls with the same file**, both running the
  same matching (`plan_import`), so the preview is exactly what happens.
  Nothing is stored between them: no half-finished imports to clean up.
- **The file is parsed on the server** with Python's `csv` module (UTF-8 with
  Excel's BOM, falling back to Latin-1), not in the browser: no new
  dependency, and one parser for preview and import. Limits: 5 MB, 10,000 rows.
- **Columns map themselves** from common header names (including separate
  first/last name columns); the owner can change any of them.
- **Matching** as planned: same email, or same phone with a compatible name
  (the AI's own `names_compatible`), is the same person; same phone with a
  different name is a possible duplicate. A person listed twice in the file
  is added once.
- **Possible duplicates are added as separate people by default**, with one
  switch to skip them all instead of a per-row choice. Same number with a
  different name is usually a household, and that's how the AI already
  treats it; a per-row choice for a 2,000-row file would be tedious.
- **Updates only fill empty fields** and are recorded in the contact's edit
  history as the owner's edits. An AI-met contact keeps `source =
  conversation` even when the import fills it in.
- **"Everyone in this file is a past customer" is on by default**: a customer
  list is what owners upload. It gives the Customer badge; a last service date
  column, if any, feeds Last job.
- **The consent record** is the `contact_imports` row with the exact
  confirmation text, the uploader and time. The import refuses to run
  without it.
- **Merge is owner-only** and picks each field side by side; empty fields are
  filled from the other contact automatically; conversations, leads,
  bookings and edit history move over; flags carry (confirmed real, past
  customer, latest service date). The merge screen warns when a phone stops
  matching future calls.

### M5

- **Off until set up.** Sending, the webhooks and the unsubscribe links all
  need the Resend domain, two webhook secrets and a link secret, which only
  David can create (docs/OPERATIONS.md §9). Until then every send is a logged
  no-op and the webhooks answer 503, so nothing half-works in prod.
- **One subdomain for both sending and receiving** (`CUSTOMER_EMAIL_DOMAIN`):
  From `"<Business>" <messages@…>`, Reply-To `reply+<token>@…`. The token is
  random per business, created on first use, so it can't be guessed.
- **Webhook checks mirror the assistant's**: Svix signature checked by hand
  (no new dependency), 5-minute replay window, 503 while the secret is unset;
  the email is fetched while Resend waits (a failure makes Resend retry) and
  handled in the background. Mail whose sender fails both DKIM and DMARC is
  ignored, so nobody can write in a customer's name.
- **Threading:** a person's emails within 30 days join one Email
  conversation; the quoted earlier message is stripped so the AI reads only
  what's new; Resend's id is stored on the message (`messages.external_id`,
  unique) so a retried webhook is saved once.
- **The AI answering is the web-chat agent** with `source="email"` and an
  email note, not a change to the shared receptionist prompt: phone calls are
  untouched, so no Vapi redeploy. Tools treat email like web chat (a booking
  link goes in the reply; no call transfer).
- **Greeting and signature are added in code.** A live check showed the
  model skipping them about half the time; now it writes only the body and
  `format_email_answer` adds "Hi <first name>," and the business name and
  strips markdown. The live check passed 3/3 after the change.
- **Approval:** no business-wide approval mode exists in the code, so M5
  adds `settings_json.email_replies_need_approval` (on by default). Drafts
  wait on the conversation; the Inbox shows them with Send / Discard and an
  edit box; the switch is on the same card (owner only). A failed automatic
  send is kept as a draft rather than lost.
- **"Stop emailing me"** (a conservative phrase list, so "can you stop by
  Tuesday" doesn't match) puts them on the unsubscribe list and the AI
  doesn't answer. Bounces and spam complaints do the same via the events
  webhook, matched to the business by the tag each email carries.
- **Unsubscribe links ask before acting**: opening the link shows a button
  (mail scanners open links); the button, or Gmail/Yahoo's one-click POST,
  unsubscribes. Links are HMAC-signed per address.
- **Owner alert for a new email uses the "lead" alert setting** (on by
  default): a customer waiting on an email answer is the same urgency as a
  new lead, and escalation alerts stay reserved for real escalations.

### M6

- **Lives under Contacts** ("Email campaigns" next to "Import contacts"), not
  a new sidebar item: campaigns are something you do to contacts, and the
  sidebar is already long. Owner only, every endpoint.
- **Recipients are snapshotted at creation**, then re-checked per email at
  send time (unsubscribed since, or emailed by another campaign this week),
  because a big list sends over several minutes and some across a night.
- **Sending**: 50 emails per scheduler run, a minute apart, only 9am–8pm in
  the business's time zone; outside that the batch moves to 9am. Not re-run
  after a restart (a cut-off batch may already have emailed people). Known
  gap: such a campaign stays "Sending" with no Resume button; fix logged in
  BACKLOG ("A campaign cut off by a deploy can stall").
- **"Hi <first name>," and the footer are added per recipient**; the owner
  writes the middle (the page says so and previews the exact email). The
  footer has the promo notice, business name and mailing address, and the
  unsubscribe link; the List-Unsubscribe headers come from M5.
- **The mailing address is its own setting** (`settings_json.mailing_address`),
  asked for on the compose page. The existing `settings_json.address` is the
  service area the AI mentions ("Seattle, WA"), not a postal address.
- **The AI draft is optional and never sent unseen.** Told not to invent
  prices, discounts, dates or guarantees; the live check (3/3) also checks
  for no greeting (we add it), no markdown, and no dollar amounts or "% off"
  the owner didn't give.
- **Complaint pause**: complaints over 0.3% of a campaign's sends (Gmail's
  limit; on a small list that's one complaint) pause every campaign of the
  business, with the reason shown, until the owner clicks Resume. Bounces
  only count.
- **"No job in N days" includes contacts with no recorded job**, so
  "customers not seen in a year" also reaches imported past customers whose
  file had no service date.
- **Default audience is "Customers only"** on the compose page: the plan's
  goal is bringing past customers back, and it's the safer starting list.

### After M6: CSV export (asked 2026-11-17)

- **Exports the current view, every page**: the same filters as the list
  (search, stage chip, Customers, Filtered, Quotes waiting, sort) through one
  shared filter function (`_matching_contacts`), so the file always matches
  what the owner was looking at. To export everyone, clear the filters.
- **Owner only**, like import: the whole list is the business's most valuable
  data, and a departing staff member taking it is the case to prevent. Each
  export is logged (`contacts.exported`, who and how many).
- **Columns round-trip**: Name, Phone, Email, Address and "Last job date" are
  headers the importer maps automatically. Labels are the page's words
  (stage, lost reason, source), dates are the business's local day, US
  phones read "(425) 555-0100".
- **"Email unsubscribed" column** so an owner moving to another email tool
  keeps honouring opt-outs.
- **Formula-looking cells are defused** with a leading apostrophe (OWASP CSV
  injection): names and addresses come from callers. Phones are exempt: we
  normalised them, so they're only "+" and digits, and the importer needs the
  "+" on international numbers.
- **UTF-8 with a BOM** so Excel shows accented names; the importer already
  reads it.
- **The browser names the file** (`contacts-YYYY-MM-DD.csv`): the API is on
  another origin and CORS doesn't expose `Content-Disposition`; exposing it
  wasn't worth a CORS change.
- **No row cap or streaming**: the list is one business's contacts (the
  import caps a file at 10,000), small enough to build in memory.
