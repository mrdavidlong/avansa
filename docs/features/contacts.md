# Contacts

A light CRM inside the dashboard. It lists everyone the AI front office has
talked to, plus the customer lists owners import, and shows how far each
person's latest request got. Owners can then win them back by email.

| Part | Status |
|---|---|
| Contacts list and contact page (stages, Customer badge, search, edit, delete) | ✅ Live |
| Spam filtering (the **Filtered** view) | ✅ Live |
| Lead outcomes (**What happened?** Booked / Quoted / Completed / Lost) | ✅ Live |
| CSV import, merging duplicates | ✅ Live |
| CSV export | ✅ Live |
| Customer email (the AI answers customers' emails) | 🚧 Built, **off** until Resend is set up ([OPERATIONS §9](../OPERATIONS.md)) |
| Email campaigns | 🚧 Built, **off** until Resend is set up |
| Greeting returning callers by name | ⏸ Deferred ([BACKLOG](../BACKLOG.md), "Greet returning callers by name") |

---

## 1. Who it's for and why

The customer is the owner of a small service business: an HVAC company, a
plumber, a med spa. Before Contacts, every call and chat became a
conversation in the Inbox and, if the person asked for service, a lead. But
the owner couldn't answer basic questions:

- "Who are my customers, and who just called once?" Robocalls, sales pitches
  and wrong numbers sat next to real customers.
- "Which quotes never turned into a job, and why?" The AI's lead stopped at
  "booked". What happened at the house was never recorded.
- "Can I email my past customers about a tune-up special?" Their customer
  list lived in a spreadsheet or another tool, and Avansa had no way to email
  anyone.
- "Can I get my list back out?" To keep a copy, hand it to a bookkeeper, or
  load it into other software.

Contacts answers these without becoming a generic CRM. PRD §9 and §18 draw
the line: no pipelines, deals, custom fields, tags, sequences or marketing
texts.

## 2. What owners see

**Contacts** in the left sidebar opens `/contacts`:

```
Contacts                                [Export CSV] [Email campaigns] [Import contacts]
[Search name, phone or email] [Sort: Last contact ▾] [Search]
(All 42) (Contacted 9) (Lead 12) (Booked 6) (Quoted 4) (Completed 8) (Lost 3)
(Customers 15) (Filtered 7) (Quotes waiting 2+ days 2)

NAME              STAGE      LATEST REQUEST   PHONE            LAST CONTACT  LAST JOB
Jennifer Park     Lead       AC Tune-Up       (206) 555-1234   2h ago        —
José Ruiz ★       Completed  Furnace Repair   (425) 555-0100   Oct 4         Oct 4
```

Each person has:

- **Stage**: how far their *latest* request got, as a pill. "Contacted"
  means they talked to the AI but asked for nothing. "Lead" means they asked
  for service and nothing is scheduled. Then "Booked", "Quoted", "Completed"
  and "Lost". A one-line key under the filter chips explains each stage
  (`contactStageDescription` in `contact-format.ts`), plus **Last job**, which
  stays empty until a job is Completed: a booked appointment isn't a job yet.
  The Leads list and lead page show the same stage names, colors and key,
  worked out the same way (`web/app/lib/lead-display-stage.ts`), so a lead
  whose bookings were all cancelled reads "Lead" on every page, not "booked".
- **Customer badge**: they've had work done. That covers a completed job, a
  lead the owner marked Completed, telling the AI "I'm an existing customer",
  or being imported as a past customer. The badge is independent of stage:
  a past customer calling about a new problem shows "Lead" plus the badge.
- **Filtered**: hidden from the list because every conversation was spam, a
  sales pitch, a wrong number or a job seeker. It's one click to restore.

A contact's page (`/contacts/{id}`) shows their details with an edit
history, every conversation, lead and booking, plus the actions:

- **Edit**: anyone on the team.
- **This is a real contact**: un-hides a filtered contact.
- **Merge**: owner only.
- **Delete**: owner only, for "please delete my information" requests.

## 3. How people use it (user flows)

### 3.1 A new caller becomes a contact (automatic)

1. Someone calls the business's AI number.
2. At the end of the call, Vapi's end-of-call report reaches
   `POST /api/v1/vapi/webhook`. `lead_tools.link_conversation_to_caller`
   finds or creates the contact by caller ID, using the same matching the AI
   uses during the call.
3. The same webhook labels the caller (§4.2).
4. The person appears in Contacts as "Contacted", or as "Lead" if the AI
   captured a request.

Web chat visitors become contacts only when they give a phone number. A name
alone would create duplicates with nothing to match on.

### 3.2 Recording what happened after the visit

1. The owner opens a lead and taps **What happened?**: Booked, Quoted,
   Completed or Lost. Lost asks for a reason: price, went with someone
   else, just wanted an estimate, decided not to, never responded, outside
   our area, or other. A Lost or Quoted request has a **Reopen as Lead**
   link under the buttons, for a mis-tap or a deal that's open again; it
   clears any lost reason. (Not on Completed: its finished bookings would
   still show the job as done.)
2. The contact's stage follows. Completed gives the Customer badge and sets
   Last job.
3. Quotes with no answer for 2+ days collect under the **Quotes waiting 2+
   days** chip, the follow-up list. The Overview shows jobs completed in the
   last 30 days and the number of quotes waiting.
4. Booked contacts whose appointment has ended with nothing recorded collect
   under the **Past appointments: what happened?** chip (`?appointments=past`,
   API `past_appointment=true`). Nothing marks a visit done on its own, so
   without this list Completed and Last job stay empty. It counts only a
   still-scheduled booking whose end time has passed; an owner's Booked tap
   with no calendar booking has no time, so it never appears. The chip hides
   at 0.

### 3.3 Importing an existing customer list

1. **Import contacts**: upload a `.csv` (up to 5 MB and 10,000 rows), saved from
   Excel, Google Sheets or the export of whatever tool they used before.
2. Columns map themselves from common header names, and the owner can
   change any of them.
3. The **preview** shows what will happen, row by row: N new, M matched to
   existing contacts, K possible duplicates, J skipped. Nothing is saved yet.
4. The owner ticks the consent confirmation, which is required. "Everyone
   in this file is a past customer" is on by default. Then they click
   Import.

Matching is conservative, because one phone often belongs to a household:

| Row vs. existing contact | Result |
|---|---|
| Same email | Same person: fill their empty fields |
| Same phone and a compatible name ("Sarah" / "Sarah Kim") | Same person: fill their empty fields |
| Same phone, different name | **Possible duplicate**: added as a separate person by default (one switch skips them all) |
| No phone and no email | Skipped |

Imports never overwrite a value someone already set. Fills are recorded in
the edit history.

### 3.4 Merging duplicates

On the contact page, **Merge** (owner only) picks the other contact. The
owner then chooses each field's value side by side. Conversations, leads,
bookings and edit history move to the surviving contact, and the other one
is deleted. If a phone number isn't kept, the screen warns that it will stop
matching future calls.

### 3.5 Exporting the list

1. Filter the list the way you want it: a search, a stage chip, Customers,
   Filtered, Quotes waiting, or a sort order.
2. **Export CSV** downloads every contact in that view as
   `contacts-YYYY-MM-DD.csv`: every page, not just the 50 on screen.

The button is owner only, the same as import. Staff see "Only the business
owner can export contacts."

The columns are Name, Phone, Email, Address, Stage, Customer (Yes/No),
Latest service, Lost reason, Last contact date, Last job date, Added date,
Added from, and Email unsubscribed (Yes/No).

- **Round-trips:** the headers are names the importer recognises, so an
  exported file imports back without remapping.
- **Readable formats:** dates are the day in the business's time zone, and
  US phones read "(425) 555-0100".
- **Opens correctly:** names with accents open correctly in Excel.
- **"Email unsubscribed":** owners moving to another email tool need this
  column to keep honouring opt-outs.

### 3.6 Customers' emails reach the AI (off until set up)

1. Avansa emails go out from `<Business> <messages@CUSTOMER_EMAIL_DOMAIN>`,
   with replies set to the business's own `reply+<token>@...` address.
2. A customer's reply reaches the AI. It answers like it does in web chat,
   and can book using the business's booking mode.
3. While **"AI email replies wait for my approval"** is on (the default),
   the answer waits as a draft in the Inbox. The owner can send it, edit it
   or discard it.
4. "Stop emailing me" in any wording puts the address on the unsubscribe
   list.

### 3.7 Sending an email campaign (off until set up)

1. **Email campaigns → New campaign** (owner only). The first time, the
   owner enters a **mailing address** (a street address or PO box). The law
   requires one in every promotional email.
2. **Pick who gets it.** The filters are stage, Customers only (the
   default), lost reason, no job in N days, and source. The preview shows
   who it reaches and who's left out and why: unsubscribed, no email, or
   already emailed this week.
3. **Write the email**, or let the AI draft it from a goal ("fall furnace
   tune-up, $89"). The AI never invents prices or discounts. The owner sees
   the exact email, including the greeting and footer, before sending.
4. **Send.** Emails go out 50 a minute, only 9am to 8pm in the business's
   time zone, and the rest wait for morning. The campaign page shows sent,
   bounced, complained and unsubscribed counts.
5. Replies land in the Inbox, and the AI answers them (§3.6).

## 4. How it works

### 4.1 The big picture

```
 Phone call (Vapi)        Web chat          Customer email (Resend)     Owner's CSV
       │                     │                       │                       │
 end-of-call webhook   chat turn + 30-min      POST /email/inbound     POST /contacts/import
       │               quiet job                     │                       │
       ▼                     ▼                       ▼                       ▼
 link_conversation_to_caller / find_or_create_customer          apply_import (consent row)
       │                                                                     │
       └──────────────►  customers  (one row per person per business)  ◄─────┘
                            │  conversations.caller_type  (spam? vendor? …)
                            │  leads.stage  (new/qualified/booked/quoted/completed/lost)
                            │  bookings.status
                            ▼
                contacts_subquery()  ← derives stage, Customer badge, Filtered,
                            │           last contact, last job, latest service in SQL
             ┌──────────────┼──────────────────┬──────────────────────┐
             ▼              ▼                  ▼                      ▼
        GET /contacts   GET /contacts/export   campaign audience      contact page
        (list + chips)  (CSV, same filters)    (campaigns.py)         GET /contacts/{id}
```

The design rule: **store facts, derive labels.** Nothing writes a contact's
stage, badge or Filtered state. `app/services/contacts.py:contacts_subquery`
computes them in SQL from leads, bookings and conversations on every read.
So a cancellation made by the AI, by the owner, or in Google Calendar all
change the stage without any code needing to remember to update it.

### 4.2 The rules that matter

**Stage** (`_stage_expression`) is computed from the contact's most recent
lead and that lead's bookings. The first rule that matches wins:

1. **Completed**: the owner marked the lead Completed, or one of its
   bookings was completed.
2. **Lost** or **Quoted**: the owner's tap.
3. **Booked**: unless every booking was cancelled or a no-show, in which
   case it's back to **Lead**.
4. **Lead**: a new or qualified lead.
5. **Contacted**: has conversations but never a lead.
6. **No stage**: an imported person with no conversations.

**Customer badge** (`_is_customer_expression`) is any one of:

- a completed booking
- a lead marked Completed
- a conversation labelled `existing_customer`
- `customers.is_past_customer`, set by the import

**Filtered** (`_is_filtered_expression`) needs all of these:

- every conversation is labelled spam, vendor, wrong_number or job_seeker
  (`NON_CONTACT_CALLER_TYPES`)
- no lead
- nobody clicked "This is a real contact"

An unclassified or "unsure" conversation keeps them visible. Showing a
questionable caller is better than hiding a real customer.

**Caller types** (`app/agents/caller_type.py`) come from a separate,
cheap LLM call (`settings.background_model`) after each conversation. The
labels are prospect, existing_customer, spam, vendor, wrong_number,
job_seeker and unsure. Calls are classified at end of call, and web chats
30 minutes after their last message (the `classify_chat_caller_type` job).
It never touches the live receptionist prompt, so no Vapi redeploy was
needed.

### 4.3 Data model

| Table / column | Holds |
|---|---|
| `customers` | One person per business. `source` (conversation / import / owner), `import_id`, `is_past_customer`, `last_service_at`, `confirmed_real_at` |
| `conversations.caller_type`, `caller_type_reason` | What kind of caller (§4.2) and the model's one-line reason |
| `leads.stage`, `stage_changed_at`, `lost_reason`, `lost_note` | The AI's stages plus the owner's outcome |
| `contact_edits` | Edit history: who (owner or AI), field, old and new value |
| `contact_imports` | One upload: uploader, time, **the exact consent text ticked**, counts |
| `email_unsubscribes` | Per business, keyed by lowercased email so it outlives deleting or merging the contact |
| `messages.external_id` | Resend's email id, for threading and de-duplication |
| `campaigns`, `campaign_recipients` | One send plus a snapshot of who it goes to, each with a status |
| `businesses.settings_json` | `email_replies_need_approval`, `email_reply_token`, `mailing_address`, `campaigns_paused` |

Every table has `business_id` and row-level security (RLS) enabled. Details
are in [ARCHITECTURE §3](../ARCHITECTURE.md).

### 4.4 Key files

| Area | Backend | Dashboard |
|---|---|---|
| List, detail, edit, delete, merge | `app/services/contacts.py`, `app/api/v1/contacts.py` | `web/app/app/contacts/page.tsx`, `[id]/*` |
| Linking calls to contacts | `app/agents/tools/lead_tools.py` (`link_conversation_to_caller`, `find_or_create_customer`, `names_compatible`) | |
| Caller types | `app/agents/caller_type.py`, `app/services/caller_type_jobs.py` | `[id]/confirm-real.tsx` |
| Lead outcomes | `app/services/lead_outcomes.py` | `web/app/app/leads/[id]/lead-outcome.tsx` |
| Import | `app/services/contact_import.py` | `contacts/import/*`, `[id]/merge-contact.tsx` |
| Export | `app/services/contact_export.py`, `contacts_for_export` in `contacts.py` | `contacts/export-contacts.tsx` |
| Customer email | `app/services/customer_email.py` (send, tokens, webhook checks), `app/services/email_inbound.py` (answering, drafts), `app/api/v1/email.py` | `web/app/app/inbox/[id]/email-draft.tsx` |
| Campaigns | `app/services/campaigns.py`, `app/agents/campaign_copy.py`, `app/api/v1/campaigns.py` | `contacts/campaigns/*` |

### 4.5 Background jobs

These run on the in-process scheduler (`app/services/scheduler.py`):

| Job | When | Does |
|---|---|---|
| `classify_chat_caller_type` | 30 min after a web chat's last message | Labels the chat's caller type |
| `send_campaign_batch` | Every minute while a campaign is sending | Emails the next 50 recipients, or reschedules itself for 9am |

### 4.6 API

All routes are under `/api/v1` and scoped to the signed-in user's business.
Another business's id answers 404.

| Route | Who |
|---|---|
| `GET /contacts` (q, stage, customers_only, filtered, quote_waiting, sort, limit, offset) | Team |
| `GET /contacts/export` (same filters, no paging) → `text/csv` | Owner |
| `GET /contacts/{id}`, `PATCH /contacts/{id}`, `POST /contacts/{id}/confirm-real` | Team |
| `DELETE /contacts/{id}`, `POST /contacts/{id}/merge` | Owner |
| `POST /contacts/import/preview`, `POST /contacts/import` | Owner |
| `/email/inbound`, `/email/events` | Resend webhooks (Svix signature checked) |
| `/email/unsubscribe` | Public, with a signed token |
| `/email/conversations/{id}/send-draft` and `/discard-draft`, `GET /email/settings` | Team |
| `PUT /email/settings` (the approval switch) | Owner |
| `/campaigns/*` | Owner |

## 5. Guardrails

**Tenant isolation.** Every query filters by the user's business. Every
endpoint has a test proving another business gets 404 or is left out.

**Owner-only actions.** These are owner only, because they lose or expose
the whole list:

- delete
- merge
- import
- export
- campaigns

**Consent.** David approved these rules in place of a legal review
([plan, "Consent rules"](../plans/contacts-and-campaigns.md)). They're
enforced in code, not left to the owner:

- **Email only.** Imported contacts are never texted, and there are no
  marketing texts at all.
- **Mailing address.** No campaign sends without one.
- **Footer on every campaign email.** It has a promotional notice, the
  business name and address, and a one-click unsubscribe link. The
  `List-Unsubscribe` headers are set too.
- **Unsubscribes take effect immediately** and are kept per business.
- **Send limits.** At most one campaign email per address per 7 days, and
  only 9am to 8pm in the business's time zone.
- **Complaint pause.** Spam complaints over 0.3% of a campaign's sends pause
  all of that business's campaigns until the owner resumes.

**The AI proposes, code decides.** The AI writes only the body of an email
reply or campaign. The greeting, sign-off and footer are added in code,
because when the prompt asked the model to add them, it followed the
instruction only about half the time. AI email answers wait for approval by
default.

**CSV injection.** Exported names and addresses come from callers. A cell
starting with `= + - @` gets a leading apostrophe, so a spreadsheet shows
it instead of running it as a formula.

**Unsubscribe links** show a button rather than unsubscribing on open,
because mail scanners open links automatically.

## 6. Setup and operations

Contacts, filtering, outcomes, import and export need no setup.

Customer email and campaigns need four Railway variables, which stay unset
until the Resend domain is configured:

- `CUSTOMER_EMAIL_DOMAIN`
- `RESEND_INBOUND_WEBHOOK_SECRET`
- `RESEND_EVENTS_WEBHOOK_SECRET`
- `EMAIL_LINK_SECRET`

Until then, sends are logged no-ops and the `/email/*` webhooks answer 503.
The steps are in [OPERATIONS §9](../OPERATIONS.md). Each export is logged as
`contacts.exported`, with the user, business and count.

## 7. Known limits

These are tracked in [BACKLOG.md](../BACKLOG.md):

- **Returning callers aren't greeted by name.** Live numbers use saved Vapi
  assistants, so there's no per-call hook to pass the caller's name. It
  needs a live-call test.
- **A campaign cut off by a deploy stays "Sending"** with no Resume button
  (P2). This can't happen until email is turned on.
- **Conversations from before M2 have no caller type** (P3). Their contacts
  show as real, which is the safe default.

## 8. Tests

| File | Covers |
|---|---|
| `tests/test_api_contacts.py` | Stages, badge, search, sorting, paging, isolation, edits, delete, caller linking |
| `tests/test_caller_types.py` | Filtered rules, restore, chat quiet-period job |
| `tests/test_lead_outcomes.py` | Outcome buttons, Lost reasons, booking and lead sync, quotes waiting |
| `tests/test_contact_import.py` | Encodings, column guessing, matching, consent, merge |
| `tests/test_contact_export.py` | Columns, filters, all pages, isolation, owner only, formula defusing, phone format, re-import mapping |
| `tests/test_customer_email.py` | Signatures, unsubscribe, threading, stop requests, drafts |
| `tests/test_campaigns.py` | Audience, exclusions, footer, send hours, batches, complaint pause |
| `tests/test_*_live.py` (`live_llm`, skipped in CI) | Real-model checks: caller types, email replies, campaign drafts |

## 9. History

- Plan, consent rules and the decisions made while building:
  [plans/contacts-and-campaigns.md](../plans/contacts-and-campaigns.md)
- PRs: #109 (M1 list), #110 (M2 caller types), #111 (M3 outcomes), #112 (M4
  import and merge), #113 (M5 customer email), #114 (M6 campaigns), #115
  (follow-ups), and CSV export
