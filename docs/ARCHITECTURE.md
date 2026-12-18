# Avansa Architecture

**High-level architecture of the Avansa system.** For internals and code
walkthroughs see the two companion docs:

- [ARCHITECTURE_DETAILS.md](ARCHITECTURE_DETAILS.md) — deep dives: agent authoring
  lifecycle, agent runtime, memory, data flows, full field-level data model.
- [OPERATIONS.md](OPERATIONS.md) — running the system: logs, debugging in dev and
  production, tracing, and known operational gaps.

Product spec and feature definitions live in [PRD.md](PRD.md); the prioritized
to-do list lives in [BACKLOG.md](BACKLOG.md). Last updated: 2026-07-28.

> **How the three "what exists / what's next" lists divide up** (one job each, so
> they don't drift): the **version table below** is the coarse *snapshot* of
> shipped vs. planned. **[BACKLOG.md](BACKLOG.md)** is the *prioritized* to-do
> list (order + effort). **[PRD.md](PRD.md)** is where each feature is *defined*
> and justified.

---

## What Avansa is (one paragraph)

Avansa is an AI receptionist (the "front office") for service businesses —
home services (HVAC, plumbing, electrical), med spa, salon, massage, legal, and
other appointment-driven businesses. A customer calls or opens the web chat, and
an AI agent greets them, answers questions about the business, collects the
details of their request, and — depending on how the owner set it up — either
takes a message, shares a booking link, or books a real appointment. The owner
watches and manages everything from a dashboard. The same product extends to new
verticals by changing the service list and the agent's instructions — not the
code.

---

## Version status at a glance

"V1" is what runs today. Later versions (V1.5, V2) are planned, not built. This
is the quick answer to "what's real vs. aspirational." For *why* and *when*, see
the linked PRD/BACKLOG sections.

| Capability | Status | What it means / current state |
|---|---|---|
| Web chat agent | ✅ V1 | LangGraph agent answers, captures leads, and books |
| Phone / voice agent (Vapi) | ✅ V1 | Same config and tools, spoken over the phone |
| Lead capture & intake | ✅ V1 | Collects name/phone/service + free-form details |
| Customer email | 🚧 Built, off until set up | Customers' emails reach the AI (Contacts M5): Resend receives replies at `reply+<token>@CUSTOMER_EMAIL_DOMAIN` (token per business in `settings_json.email_reply_token`), `POST /email/inbound` fetches and checks DKIM/DMARC, the email joins the contact's email conversation (channel `email`), and the web-chat agent answers with an email note (`run_chat_turn(source="email", channel_note=...)`; greeting and signature added in code). Answers wait as a draft on the conversation (`state_json.email.draft`) while `settings_json.email_replies_need_approval` is on (default); the owner sends or edits it from the Inbox. Sending is `app/services/customer_email.py`, separate from the owner-alert sender. Setup: OPERATIONS §9 |
| Email campaigns | 🚧 Built, off until email is set up | Contacts → Email campaigns (owner only): pick contacts (stage, customers only, lost reason, no job in N days, source), write one email or let the AI draft it (`app/agents/campaign_copy.py`), send. `app/services/campaigns.py` snapshots recipients (`campaign_recipients`), then the `send_campaign_batch` job sends 50 a minute within 9am–8pm business time. Enforced: mailing address required (`settings_json.mailing_address`), promo notice + address + one-click unsubscribe in every footer, unsubscribe list, one campaign email per address per 7 days, spam complaints over 0.3% of a campaign's sends pause all the business's campaigns (`settings_json.campaigns_paused`) until the owner resumes. Email only, never texts. |
| Contacts | ✅ Live | Feature guide: [features/contacts.md](features/contacts.md). `/contacts`: everyone the front office talked to, over the `customers` table, with a derived **stage** (Contacted / Lead / Booked / Quoted / Completed / Lost from the most recent lead and its bookings: a completed booking means Completed, a booked lead whose bookings were all cancelled or no-shows is Lead again) and a **Customer** badge (a completed booking), search, chip counts, edit (recorded in `contact_edits`, owner and AI edits alike) and owner-only delete (blocked by an upcoming booking; SMS opt-outs survive). Every call from a usable caller ID is linked to a contact at end of call (`lead_tools.link_conversation_to_caller`). **Caller types** (M2): every conversation is labeled prospect / existing_customer / spam / vendor / wrong_number / job_seeker / unsure by a background LLM call (`app/agents/caller_type.py`; calls at end of call, web chats after 30 quiet minutes via the `classify_chat_caller_type` job). A contact whose conversations are all spam/vendor/wrong number/job seeker, with no lead, is hidden under **Filtered** until a team member clicks "This is a real contact" (`customers.confirmed_real_at`); `existing_customer` also gives the Customer badge. Logic in `app/services/contacts.py`. Plan: [plans/contacts-and-campaigns.md](plans/contacts-and-campaigns.md) |
| Appointment booking (native calendar) | ✅ V1 | Built-in availability + booking |
| Google Calendar two-way sync | ✅ V1 | Opt-in per business |
| Knowledge base (document search) | ✅ V1 | Owner adds URLs/PDFs/text; agent searches them |
| Agent authoring (Settings UI) | ✅ V1 | Owner edits tone, instructions, intake, opening line |
| SMS booking link + STOP opt-out | ✅ V1 | Outbound: texts the booking link. Inbound SMS handles **only** STOP/HELP/START compliance keywords — there is **no chat conversation over SMS** |
| Booking-moved and cancelled texts | ✅ V1 | Feature guide: [features/customer-texts.md](features/customer-texts.md). When the owner moves a booking (`PATCH /bookings/{id}` with new times, `POST /bookings/{id}/reschedule`) or cancels one (`PATCH` with `status=cancelled`, `POST /bookings/{id}/cancel`), `app.services.booking_notifications` texts the customer through `send_sms` (opt-outs apply) and returns the outcome as `BookingRead.customer_text_status` |
| Owner dashboard (inbox, leads, bookings) | ✅ V1 | Review / edit / cancel |
| Conversation sentiment scoring | ✅ V1 | How the *customer* felt (`positive`/`neutral`/`negative`), scored per conversation with a 0–100 score and a one-line reason. Shown on the conversation detail page. Scored eagerly at end-of-call for phone, lazily on open for chat; cached in `conversations.state_json`. Not yet filterable or aggregated — see §11 and BACKLOG |
| Conversation escalation ("Needs human") | ✅ V1 | Whether a human needs to call the customer back — a separate question from sentiment. Set by the `handoff_to_human` agent tool, live during the conversation. Real columns on `conversations` (filterable/countable from day one); Inbox badge + filter + "Mark handled" action. See §11 |
| Team alerts | ✅ V1 | Alerts the business's **alert list** on escalation, new booking, and new lead; an off-by-default "every conversation" toggle is also available. Configured in Settings → Team & alerts: the list is the `alert_recipients` table (`AlertRecipient`: name, phone, email, text/email on, takes live calls, order, SMS consent), events are `settings_json.notify_on_*` (`app.models.business_notify_on()`). Every person who replied YES is texted and everyone who chose email is emailed, all at once. A newly added number gets one "Reply YES" text with a contact card (vCard at `GET /api/v1/alerts/{business_id}/contact.vcf`) and no alerts until it replies YES; YES/STOP to `/sms/inbound` update consent on every list with that number. Replaced `settings_json.notification_phone` on 2026-11-08 (migrated as a consented "Owner"). Best-effort and non-blocking — `notify_owner()` never raises, so a notification failure can't break the underlying booking/lead/escalation. Sends through the same shared-number `send_sms()` used for booking links, so it also respects the STOP opt-out ledger. Each attempted alert is recorded on the triggering conversation (`state_json.owner_notifications`) and shown as "Owner Alerts" on the conversation page; the escalation alert deep-links to that page. Templates stay plain ASCII so alerts don't fall into UCS-2 and double their SMS segment count. Escalation alerts fall back to email when the text can't reach the owner (see [Conversation escalation](#conversation-escalation-v1)) |
| LangSmith tracing wired into code | ✅ V1 | Traces tagged with `business_id`/`conversation_id`; on in local dev and the CI evals; **off in prod** until LangSmith is added to the privacy policy — see §11 |
| Lead scoring | ⏳ V1.5 | Rank **leads** (likelihood-to-book / urgency / value) so owners work the hottest first. The `leads.score` column exists but **nothing computes it** yet. Distinct from conversation sentiment above: that scores *how a conversation went*, this would score *how promising a lead is*. (PRD §9) |
| Dynamic intake per service | ⏳ V1.5 | Ask different intake questions depending on the service, driven by each service's `intake_schema_json` (e.g. Botox asks "pregnant or nursing?"). The column is **seeded but not read** yet — intake is a fixed set today. |
| Follow-up automation | ⏳ V1.5 | Auto-create and send timed SMS nudges (missed-call recovery, quote follow-up, appointment reminder, review request). The table + review API exist, but **nothing generates or sends** them. (PRD §8.5, §10) |
| Missed-call recovery | ⏳ V1.5 | If a forwarded call goes unanswered, auto-text the caller within ~60s to save the lead. Designed, **not wired**. (PRD §8.2) |
| Returning-customer continuity | ⏳ V1.5 | Tie a person to one `customer` by phone across **both** web and phone, and carry their prior lead/booking + a short summary into the next conversation (not a word-for-word replay). Today each conversation is siloed. (BACKLOG) |
| Tool-log viewer (UI/API) | ⏳ V1.5 | Audit rows exist; readable via SQL only. Small build — see §11 + BACKLOG |
| 7-day transcript auto-delete | ⏳ V1.5 | Stated privacy policy; **no purge job exists** — transcripts are currently kept indefinitely (audio is never stored). See OPERATIONS.md |
| Housecall Pro integration | ⏳ V1.5 | The booking-adapter interface is ready for it |
| Web chat takeover | ✅ V1 (2026-11-08) | A person joins a customer's web chat and the AI stays silent until "Hand back to AI" (`app/services/takeover.py`). Join from the claim page ("Reply in chat", only while the customer's widget checked in within 30s; claimer only) or from the Inbox (Take over / reply box / Hand back; a reply takes over first). Replies are `Message(sender_type="owner", sender_name=...)`; the widget checks `GET /api/v1/chat/messages` every 3s (cursor overlaps 10s; ids dedupe). If the AI promised a person and nobody joined within 3 minutes, the widget's next check posts "someone will call you back" once. After hand-back the AI sees team replies labeled "[Tom from the team wrote:]" |
| Live call transfer | ✅ V1, off by default (2026-11-08) | Per business, two settings (Settings → Team & alerts): emergencies `settings_json.live_transfer` = off / after_hours / always, and "wants a person" `settings_json.live_transfer_person` = off / after_hours. On a phone call the AI's `transfer_to_team` tool (emergency, or the caller asks for a person) flags the escalation without alerts, then has Vapi transfer the caller (live call control, `call.monitor.controlUrl`) to Avansa's bridge number (`LIVE_TRANSFER_BRIDGE_NUMBER`), whose voice webhook `/api/v1/transfer/inbound` runs our own TwiML (`app/api/v1/transfer.py`, `app/services/live_transfer.py`). Not a Twilio redirect (Vapi hangs the call up when its stream stops) and not Vapi's transfer straight to a person (no ring timeout, drops unanswered calls). It rings the "takes live calls" people in list order, at most 3, 15s each (under carrier no-answer forwarding, so no loop), from the business's Avansa line; each gets a heads-up text once their phone is ringing, and the person who picks up hears who and why and must press 1 (voicemail can't). Nobody: the caller hears the team was alerted, and the whole list gets the urgent alert with claim links. Every ring is recorded in `state_json.live_transfer`. Details: [features/live-transfer.md](features/live-transfer.md). **Not yet proven on a real call** |
| Specialized agents (qualification/booking/followup) | ⏳ V1.5+ | Split the one concierge into focused sub-agents. Rows exist; only concierge runs. **Tradeoff:** more agent hops = more latency, so only worth doing if it doesn't slow replies to the customer (great multi-agent showcase *if* kept off the critical path — see [ARCHITECTURE_DETAILS.md](ARCHITECTURE_DETAILS.md#agent-to-agent)) |
| Boulevard / Mindbody adapters | 🔭 V2 | Other verticals' scheduling systems |
| Legal conflict-checks | 🔭 V2 | For law firms: before taking a matter, verify the firm doesn't already represent the opposing party (a legal-ethics requirement). Needs conflict fields + checks |

---

## 1. Stack

| Layer | Choice | Rationale |
|---|---|---|
| Frontend (dashboard) | Next.js 14 (App Router) + Tailwind + shadcn/ui | Ships fast; deploys to Vercel |
| Backend (API) | Python 3.14 + FastAPI (async) | Strong fit for AI orchestration; async throughout. `requires-python = ">=3.12"`; local venvs run 3.14, the prod container 3.12 |
| ASGI server | uvicorn (`uvicorn[standard]` → `uvloop` + `httptools`) | FastAPI is only a library; uvicorn owns the socket and **runs the event loop every `async def` executes on**. One worker = one loop = one thread, so concurrency is *cooperative*: requests interleave only at `await` points. That's why a single blocking call (sync driver, `requests`, `agent.invoke`) stalls every other conversation — see §5 |
| Database | Postgres + pgvector | Standard SQL; the `pgvector` extension stores the document-search embeddings |
| ORM | SQLAlchemy 2.0 (async) | Mature, fully async — no blocking DB calls |
| Agent framework | LangGraph (`create_react_agent`) over LangChain | Runs the "think → use a tool → read result → repeat" loop for us |
| LLM (the agent's "brain") | **OpenAI by default**; production web chat runs on **Claude Haiku 5.5** (since 2026-12-14) | Set `LLM_PROVIDER=openai\|anthropic`; `CHAT_LLM_PROVIDER` overrides it for web chat only. **Three independently tunable surfaces**, because their pressures differ: `chat_model` (reasoning depth; latency invisible), `voice_model` (first-token latency, felt every turn on a call), `background_model` (cost per call — sentiment scoring, nobody waiting). Defaults: `gpt-4o` / `gpt-4o-mini` / `gpt-4o-mini` |
| Voice | Vapi | Wraps the phone line + speech-to-text + the LLM + text-to-speech for phone calls |
| Phone numbers | Twilio (Front Office subaccount) | Every business's AI line is a Twilio number we own, imported into Vapi (§9) |
| SMS | Twilio (shared number) | Booking-link, booking-moved and booking-cancelled texts to customers, team alerts (outbound); STOP opt-outs (inbound) |
| Auth | Supabase (login) + a dev fallback user | Real logins in production; local dev auto-signs-in a seeded owner |
| Background jobs | In-process scheduler (`app/services/scheduler.py`) + `scheduled_tasks` table | ✅ Shipped 2026-11-08; registered jobs are listed in [Scheduled jobs](#scheduled-jobs) |
| Hosting | **Supabase** (Postgres + Auth) · **Railway** (API) · **Vercel** (dashboard + landing) | Deploy-from-GitHub; see [PRODUCTION_SETUP.md](PRODUCTION_SETUP.md) |
| Package managers | `uv` (Python) + `pnpm` (Node) | Fast installs |
| Repo | Single repo (`web/`, `api/`, `vapi/`, `docs/`) | Easier solo development |

**Three terms from that table, briefly:**

- **ASGI** (Asynchronous Server Gateway Interface) — the standard contract
  between a Python web server and a web framework, and the async successor to
  WSGI (which was request-in/response-out and had no notion of awaiting). It's
  what lets uvicorn and FastAPI be chosen independently: uvicorn handles sockets
  and HTTP, then calls our `app` object; swapping in another ASGI server
  (Hypercorn, Daphne) would need no route changes.
- **uvloop** — a drop-in replacement for asyncio's default event loop, built on
  libuv (the C library behind Node.js). Materially faster at scheduling
  coroutines and I/O; installed automatically by `uvicorn[standard]`, so this is
  the loop our `await`s actually run on.
- **httptools** — a fast C HTTP parser (bindings to the Node.js parser), used
  instead of uvicorn's pure-Python one to turn raw bytes into requests.

Neither uvloop nor httptools changes how our code is written — they're the
`[standard]` extra's performance swap-ins for two pieces uvicorn would otherwise
do in Python.

## 2. System diagram (how the pieces connect)

```
                    [ Customer ]
             web chat │ phone call │ SMS (STOP/HELP only)
                      ▼
        ┌────────────────────────────────────┐
        │  Channels                          │
        │  • Web chat widget → FastAPI       │
        │  • Vapi (phone) → FastAPI webhook  │
        │  • Twilio (SMS): outbound booking- │
        │    link texts; inbound = opt-outs  │
        └───────────────┬────────────────────┘
                        ▼
        ┌────────────────────────────────────┐
        │  Agent runtime                     │
        │  LangGraph agent over the LLM      │
        │  + a fixed set of tools            │
        └───────────────┬────────────────────┘
             tools read/write │        │ searches
                              ▼        ▼
        ┌──────────────────────┐   ┌─────────────────────────┐
        │  Postgres (business  │   │  Knowledge base         │
        │  data): customers,   │   │  documents → chunks →   │
        │  leads, conversations│   │  embeddings (pgvector)  │
        │  bookings, agents…   │   └─────────────────────────┘
        └──────────┬───────────┘
                   ▼
        ┌────────────────────────────────────┐
        │  Integrations (adapters)           │
        │  Google Calendar (V1)              │
        │  Housecall Pro (V1.5) …            │
        └────────────────────────────────────┘

  Audit trail: every tool the agent uses is recorded in `tool_logs`.
  (A log viewer and error dashboard are planned — see OPERATIONS.md.)
```

## 3. Data model (Postgres tables)

*(Data model comes before the API surface (§10) on purpose: the endpoints act on
these nouns — leads, bookings, conversations — so it's easier to read the tables
first, then the API.)*

Every business-scoped table has a `business_id` foreign key with an index, and
every query filters by it, so one business can only ever see its own data.

A quick disambiguation, because two tables sound alike: **`users`** are the
people who *log in to run the business* (the owner and staff). **`customers`**
are the business's *end customers* — the people who call or chat in. They are
completely separate.

| Table | What it represents |
|---|---|
| `businesses` | The account/tenant — one row per business. The root every other row hangs off of; holds settings (hours, booking mode, etc.). |
| `users` | People who log in to operate the business (owner / staff). **Not** the callers. |
| `customers` | The business's end customers (callers and chatters). A returning customer is matched on phone number (E.164) **plus a compatible name**; the same number with a clearly different name is a separate customer (shared household phone). |
| `conversations` | One chat or phone thread between a customer and the AI. `caller_type` / `caller_type_reason`: what kind of caller it was (Contacts M2), null until classified. |
| `messages` | The individual turns inside a conversation (each customer / AI / owner utterance). |
| `leads` | A captured service request — the intake record ("customer X wants service Y"). `stage` is new / booked (set by the AI) or quoted / completed / lost (the owner's "What happened?" taps, Contacts M3); `stage_changed_at`, `lost_reason`, `lost_note`. Logic in `app/services/lead_outcomes.py`. |
| `contact_imports` | One CSV upload of the owner's customer list (Contacts M4): who uploaded it, when, the exact confirmation ticked (the consent record: imported contacts are email-only), and the counts. Contacts it brought in have `customers.source = "import"` and `import_id`; `customers.is_past_customer` and `last_service_at` come from it. Logic in `app/services/contact_import.py`. |
| `campaigns` | One-off email campaign: subject, body, the filters used, status (sending / sent / paused), counts (recipients, sent, skipped, bounces, complaints). |
| `campaign_recipients` | Each address a campaign goes to and what happened (pending / sent / skipped / failed, with a reason); indexed on (business, email, sent_at) for the 7-day limit. |
| `email_unsubscribes` | Per-business email unsubscribe list (lowercased address, reason: link / reply / bounce / complaint). Checked before every campaign send; doesn't stop the AI answering an email the person sent us. Keyed on the address, so it survives contact deletes and merges. |
| `contact_edits` | Edit history for a contact (`customers` row): who (`owner` = a signed-in team member, or `ai`), which field, old and new value. Written by `PATCH /contacts/{id}` and the AI's `update_customer_contact`; deleted with the contact. |
| `service_catalog_items` | The services a business offers (name, price range, duration). `price_note` says what the price covers when it isn't the whole cost; the agent says it with the price ([features/services.md](features/services.md)). |
| `providers` | The people/resources who do the work (e.g. technicians) and can be booked. `skills_json` lists what each can do; a service's `required_skills_json` limits who is offered for it (`provider_can_perform()`; empty = anyone). |
| `provider_availability` | Each provider's weekly working hours. |
| `bookings` | A scheduled appointment — a lead that got a real time on the calendar. |
| `followups` | A planned outreach (reminder, missed-call recovery). Table + review API exist; automatic sending is not built (V1.5). |
| `alert_recipients` | The people on a business's alert list, in order: channels, SMS consent (pending / granted / declined), and whether they take live emergency calls. See "Team alerts" in the status table. |
| `escalation_claim_links` | One "Take it" link per person per escalation: a hash of the token, who it was for, when it expires. See "Conversation escalation". |
| `scheduled_tasks` | Jobs set to run later (a `kind`, a due time, a payload), run by the in-process scheduler. `business_id` is null for jobs across all businesses. See [Scheduled jobs](#scheduled-jobs). |
| `agents` | The AI's configuration for a business (personality, instructions, intake questions). One row per agent type; only `concierge` runs today. |
| `knowledge_sources` | Documents/URLs the owner added for the agent to reference. |
| `knowledge_chunks` | Those documents split into small searchable pieces, each with an embedding (a numeric fingerprint used for similarity search). |
| `integrations` | Connected external accounts (e.g. Google Calendar) with their access tokens. |
| `tool_logs` | Append-only record of every action the AI took — the audit trail. |

**How the tables relate** (arrows point from child to the parent it belongs to):

```
                        ┌─────────────┐
                        │  businesses │  ← the tenant root
                        └─────────────┘
        ┌───────────┬────────┬───────┴────┬──────────┬─────────────┬───────────┐
        ▼           ▼        ▼            ▼          ▼             ▼           ▼
     users      customers  agents   service_    providers   knowledge_   integrations
                    │        (1 per   catalog_      │          sources         │
                    │         type)   items         │           │              │
                    │                   │           ▼           ▼           tool_logs
                    │                   │      provider_    knowledge_
                    │                   │      availability   chunks
                    ▼                   │
              conversations             │
                    │  │                │
       (customer_id)│  │(lead_id)       │
                    │  ▼                ▼
                    │ leads ──(service_id)──► service_catalog_items
                    │  │
                    ▼  ▼
                 messages         bookings ──► provider, lead, customer, service
              (1 conversation      (a lead with a scheduled time)
               → many messages)
```

Full column-by-column notes (field meanings, the possible values for
status/channel/stage fields, and what each JSON column holds) are in
[ARCHITECTURE_DETAILS.md — Data Model](ARCHITECTURE_DETAILS.md#data-model).

## 4. Agent authoring (how an owner shapes the AI)

This is the heart of the product: an owner doesn't write code or wire up a
flowchart to configure their receptionist. An **agent is a configuration row**,
not a program. The owner edits a handful of plain-English settings, and those
settings become the AI's instructions on the very next conversation.

**What an owner can change** (in Settings → Concierge Agent), all stored on the
business's row in the `agents` table
([`api/app/models/__init__.py:455`](../api/app/models/__init__.py#L455)):

- **Tone** — a preset personality (`friendly_concise`, `professional`, `warm`).
- **Instructions** — free-form guidance appended verbatim ("we don't service
  rentals", "always mention the summer tune-up special").
- **Intake questions** — optional custom questions that replace the default set.
- **Opening message** — the first thing the AI says.
- **Uses knowledge base?** — whether the agent may search the owner's documents.
- **Voice agent on/off** — whether the phone line is answered by the AI.

Separately, on Settings → Appointment Booking, the owner picks a **booking
mode** (`none` / `preferred_time` / `booking_link` / `calendar`) that decides how
far the AI goes on scheduling — from "just take a message" to "book a real slot."

**The authoring flow — one glance:**

Two things happen at two different times: the owner's edit is **written** to one
row, and that row is later **read** to build a prompt. Each arrow is labelled
with what triggers it.

```
╔══ WRITE — when the owner hits save ════════════════════════════════════╗
║                                                                        ║
║   Owner edits Settings ▸ Concierge Agent                               ║
║        │ PATCH /api/v1/agents/{id}            agents.py:62             ║
║        ▼ (writes the row and returns — no rendering, no Vapi call)     ║
║   ┌────────────────────────────────────────────────────┐               ║
║   │  agents row  +  business.settings_json             │ ◄─ the single ║
║   └────────────────────────────────────────────────────┘    source of  ║
║        │ the dashboard THEN makes a second call:              truth    ║
║        │ POST /api/v1/agents/deploy  (debounced ~2s,                   ║
║        │ settings-tabs.tsx:101, so a burst of edits = one deploy)      ║
║        ▼ deploy_to_vapi()                     :672                     ║
║   render_vapi_assistant()  ──HTTP──►  Vapi stores the assistant and    ║
║        :169                           returns vapi_assistant_id        ║
║                                                  │                     ║
║   persisted to business.settings_json  ◄─────────┘                     ║
║   .vapi_assistant_id — so the next deploy PATCHes that assistant       ║
║   instead of creating a duplicate, and provision-phone can bind a      ║
║   number to it                                                         ║
╚════════════════════════════════════════════════════════════════════════╝
                            │
             every read below re-loads from those same rows
             via _load_config()                agent_config_service.py:76
                            │
╔══ READ — when a conversation happens ══════════════════════════════════╗
║                            ▼                                           ║
║              ONE prompt template: concierge.j2                         ║
║                  ┌─────────┴──────────────┐                            ║
║                  ▼                        ▼                            ║
║        render_system_prompt()     (voice was already rendered          ║
║             :114                   at deploy time — Vapi serves        ║
║                  │                 its stored copy)                    ║
║                  ▼                        ▼                            ║
║        Web chat: rendered fresh    Phone: Vapi runs the call from      ║
║        on EVERY turn               the assistant it has stored;        ║
║        (graph.py:359)              our API is called only for tools    ║
╚════════════════════════════════════════════════════════════════════════╝
```

**Consequence worth knowing:** because voice is rendered eagerly at deploy and
chat lazily per turn, the two can disagree. Chat picks up a settings change on
the very next message; the phone only picks it up once a deploy succeeds. If that
`POST /agents/deploy` fails, the owner still sees their change saved (the `PATCH`
succeeded on its own) while the phone keeps running the previous prompt. The
"Last synced" timestamp in Settings (`settings-tabs.tsx:2157`) is the signal to
check, and `run_vapi_tool_call` re-validates booking mode server-side as a
backstop against exactly this drift.

Code: [`PATCH /agents/{id}`](../api/app/api/v1/agents.py#L62) ·
[`_load_config`](../api/app/agents/config/agent_config_service.py#L76) ·
[`render_system_prompt`](../api/app/agents/config/agent_config_service.py#L114) ·
[`render_vapi_assistant`](../api/app/agents/config/agent_config_service.py#L169) ·
[`deploy_to_vapi`](../api/app/agents/config/agent_config_service.py#L672) ·
[`concierge.j2`](../api/app/agents/config/templates/concierge.j2)

**One template, two render paths (not two separate prompts).** Chat and voice
are driven by the *same* template (`concierge.j2`) and the *same* configuration.
They differ only through a single "is this voice?" flag plus a voice-only
wrapper. We do it this way for two reasons:

1. **One source of truth.** The owner configures once, and chat and phone agree
   on services, prices, hours, booking mode, tone, and instructions. There's no
   second *template* to keep in sync and drift out of alignment — though the
   rendered voice config does live as a replica inside Vapi, which is what the
   deploy-on-save above keeps current.
2. **The channels genuinely differ.** Voice keeps replies short for low latency,
   reads the SMS-consent wording out loud word-for-word, *texts* the booking
   link (chat just pastes it), and needs its date resolved fresh on every call.
   The single flag lets one template honor those differences without a fork.

**Nice touch for authoring:** two preview endpoints
([`GET /api/v1/agents/preview/system-prompt` and `/preview/vapi-assistant`](../api/app/api/v1/agents.py#L202))
render exactly what the live agent will use, so the effect of a settings change
can be seen without starting a conversation.

Full lifecycle — where the defaults come from, how `concierge.j2` is structured,
how tone maps to prompt text, and the exact deploy-to-Vapi mechanics — is in
[ARCHITECTURE_DETAILS.md — Agent Authoring Lifecycle](ARCHITECTURE_DETAILS.md#agent-authoring).

## 5. Agent runtime (how a conversation actually runs)

### 5.1. The ReAct loop (reason → act → observe → repeat)

**Pattern: one LangGraph "ReAct" agent per conversation** — [`api/app/agents/graph.py`](../api/app/agents/graph.py).
ReAct (Reasoning + Acting) is a loop where the LLM reasons about what to do, calls a tool,
observes the result, and repeats until it has an answer. **LangGraph runs that loop for us;
the LLM decides which tool to call.**

**The loop mechanics** (implemented by LangGraph's `create_react_agent`):

```
┌─────────────────────────────────────┐
│ 1. REASON                           │
│ LLM reads: prior messages +         │
│   system prompt + available tools   │
│ → chooses next action (call a tool  │
│   or return a final answer)         │
└──────────────┬──────────────────────┘
               │
               ▼
        ┌──────────────────┐
        │ 2. ACT           │
        │ Call the chosen  │
        │ tool with args   │
        └────────┬─────────┘
                 │
                 ▼
        ┌──────────────────────────┐
        │ 3. OBSERVE               │
        │ Tool returns a result;   │
        │ LLM reads it and reason  │
        │ about the next move      │
        └────────┬─────────────────┘
                 │
         ┌───────┴────────┐
         │                │
         ▼                ▼
    Another         Final answer
    tool call?      (stop)
         │
         └──→ Back to step 1
```

**Concrete example — a customer calls asking about warranty:**

```
TURN 1: Customer asks "What's covered under warranty?"

1. REASON
   LLM reads: "Customer asked about warranty. Available tools: 
   search_knowledge, create_lead, get_availability, ..."
   → Decision: "Need to search the knowledge base for warranty info"

2. ACT
   LLM calls: search_knowledge(query="warranty coverage")
   
3. OBSERVE
   Tool returns: "5-year parts warranty. Labor covered for first 90 days. 
   Does not cover damage from user neglect or power surges."
   
   LLM reads this result and reasons: "Good, I have warranty details.
   Customer asked a simple question, doesn't need other tools."
   → Decision: "Return the answer directly"
   
   (Loop ends; LLM outputs the final response)

REPLY: "We offer a 5-year parts warranty. Labor is covered for the 
first 90 days. The warranty doesn't cover damage from neglect or 
power surges. Does that answer your question?"

───────────────────────────────────────

TURN 2: Customer says "OK, I want to book an appointment"

1. REASON
   LLM reads conversation history + "Customer wants to book"
   → Decision: "Need availability and booking tools"

2. ACT (first tool)
   LLM calls: get_availability(service_type="HVAC", date_preference="soon")
   Tool returns 3 available slots

3. OBSERVE
   LLM reads slots: "Monday 2pm, Tuesday 10am, Wednesday 3pm"
   → Decision: "Customer hasn't picked yet, offer the options"
   
   (Loop ends; LLM returns the slot options)

REPLY: "Great! I have three openings: Monday at 2pm, Tuesday at 10am, 
or Wednesday at 3pm. Which works best?"

───────────────────────────────────────

TURN 3: Customer says "Tuesday at 10am"

1. REASON
   LLM reads: "Customer picked Tuesday 10am" + system prompt says 
   "calendar mode enabled — you can book"
   → Decision: "Call create_booking with the selected slot"

2. ACT
   LLM calls: create_booking(service_type="HVAC", 
               date="2026-10-14", time="10:00", customer_name="John")
   Tool returns: { "status": "confirmed", "id": "bk_123", ... }

3. OBSERVE
   LLM reads: "Booking confirmed for Oct 14 at 10am"
   → Decision: "No more tools needed, summarize the booking"
   
   (Loop ends)

REPLY: "Perfect! Your HVAC service is booked for Tuesday, Oct 14 
at 10:00 AM. We'll see you then!"
```

**Key insight:** The loop continues as long as tools are needed. Once the
LLM decides it has enough information to answer the customer, it stops 
calling tools and returns the final response.

**Code: LangGraph's `create_react_agent`** — [`api/app/agents/graph.py` lines 418–422](../api/app/agents/graph.py#L418):

```python
agent = create_react_agent(
    model=_build_llm(),                     # OpenAI gpt-4o by default; Claude if configured
    tools=get_tools(mode=mode),             # only the tools this booking mode allows
    prompt=system_prompt,                   # rendered fresh from DB config this turn
)
```

`create_react_agent` is a LangGraph prebuilt agent that wraps the LLM with the loop above.
It builds a state machine (a graph) where:
- **Nodes** are: reason (call the LLM), act (execute a tool), observe (read the result)
- **Edges** route between them based on whether the LLM chose a tool or returned a final answer

The agent is **stateless** — it holds no memory between calls. All state lives in the
`messages` list passed to it.

**Invoking the loop** — [`api/app/agents/graph.py` lines 467](../api/app/agents/graph.py#L467):

```python
result = await agent.ainvoke({"messages": lc_messages}, config=run_config)
```

This single `await` runs the *entire* ReAct loop — potentially several LLM round trips
plus tool calls (often 2–5 seconds) — and returns when the LLM decides it's done. The
`messages` list in `result` has new `AIMessage` and `ToolMessage` entries appended to it,
showing the full reasoning chain.

### 5.2. One chat turn (web chat flow)

Each web-chat turn — [`api/app/agents/graph.py` lines 352–494](../api/app/agents/graph.py#L352):

1. **Load and render** — [`api/app/agents/graph.py` lines 371–421](../api/app/agents/graph.py#L371):
   - Load the conversation's prior `messages` from Postgres and convert them to the
     LLM's message format ([`_db_messages_to_langchain`](../api/app/agents/graph.py#L243))
   - Render the system prompt fresh from the `agents` + `businesses` +
     `service_catalog_items` rows (see §4)
   - Wire the LLM and available tools into a fresh agent graph

2. **Execute the ReAct loop** — [`api/app/agents/graph.py` lines 425–467](../api/app/agents/graph.py#L425):
   - Append the customer's message to the history
   - Call `agent.ainvoke()`, which runs the full reason → act → observe loop
   - The loop can call any tool the booking mode allows

3. **Extract and return** — [`api/app/agents/graph.py` lines 469–494](../api/app/agents/graph.py#L469):
   - Extract the final `AIMessage` from the result
   - Apply post-processing (deterministic slot formatting for calendar mode)
   - Return the reply text to the chat widget

**The core wiring is deliberately tiny** — one call builds the whole graph
(lines 418–422 above):

```python
mode = business_booking_mode(business)      # e.g. "calendar" or "none"

agent = create_react_agent(
    model=_build_llm(),                     # OpenAI gpt-4o by default; Claude if configured
    tools=get_tools(mode=mode),             # only the tools this booking mode allows
    prompt=system_prompt,                   # rendered fresh from DB config this turn
)

lc_messages = _db_messages_to_langchain(prior_messages)   # replay full history
lc_messages.append(HumanMessage(content=user_message))
result = await agent.ainvoke({"messages": lc_messages}, config=run_config)
```

**Concurrency: that one `await` is the whole story** — [`api/app/agents/graph.py` line 467](../api/app/agents/graph.py#L467).
The `ainvoke` call runs the *entire* ReAct loop — several LLM round trips plus tool calls,
often 2–5 seconds — and the `await` is where this request yields the event loop so
other conversations can advance (§1). Two consequences:

- **Nothing may block inside this path.** There are no threads to fall back on:
  one uvicorn worker is one loop on one thread, so a sync call anywhere below
  this line freezes every other request for its duration. Hence async SQLAlchemy
  and `httpx` rather than a sync driver or `requests`.
- **The agent's own tools run concurrently during it.** LangGraph fans out the
  tool calls in a single assistant message with `asyncio.gather`, and they all
  share the one `AsyncSession` stashed in a ContextVar just above
  ([`graph.py:389`](../api/app/agents/graph.py#L389)). Concurrent but never
  parallel — which is what `tool_session_lock` and `@serialize_session` exist to
  make safe, after an overlapping flush silently dropped a `state_json` write
  (§3 of [ARCHITECTURE_DETAILS](ARCHITECTURE_DETAILS.md#conversation-state)).

### 5.3. Voice agent (Vapi runs the loop)

**Phone calls run differently.** The ReAct flow described above (§5.1–5.2) happens in
*web chat*. On a phone call, Vapi hosts the loop itself — we don't run it.

There is no per-turn render on a phone call: Vapi hosts the ReAct loop using
the assistant pushed to it at deploy time (§4) and stored under
`business.settings_json.vapi_assistant_id`. Our API is invoked only for
`tool-calls` (the agent needs a tool executed) and the end-of-call report (to extract
the outcome and save it). So:

- **Chat:** ReAct loop runs per turn in our API (line 467 above) → fresh system prompt
- **Voice:** ReAct loop runs per call inside Vapi → our API is called only for tool webhooks

**Consequence:** a settings change reaches chat on the very next message, but reaches
the phone only after a deploy succeeds. See §9 and
[ARCHITECTURE_DETAILS §10](ARCHITECTURE_DETAILS.md#vapi-vs-chat).

### 5.4. Memory model (no checkpoint store)

There is **no separate memory store and no checkpoint store** — the agent's
memory *is* the Postgres conversation. State is rebuilt from the `messages` rows
every turn, which keeps V1 simple. Within a conversation the agent sees the
**entire** history (all prior turns); across conversations, durable facts live on the `customers`
and `leads` records rather than by replaying old transcripts.

### 5.5. Tools (the ReAct action set)

**Tools** ([`api/app/agents/tools/`](../api/app/agents/tools)) — the fixed set of
actions the LLM can choose to call during a ReAct loop. Which tools are available depends on the
booking mode (§4); every tool call the LLM makes is recorded in `tool_logs` for the audit trail.

| Tool | What it does |
|---|---|
| [`search_knowledge`](../api/app/agents/tools/search_knowledge.py#L42) | Searches the owner's documents (see §8) |
| [`create_lead`](../api/app/agents/tools/lead_tools.py#L52) | Creates the customer + lead record |
| [`update_lead_intake`](../api/app/agents/tools/lead_tools.py#L529) | Saves extra intake details + a short conversation summary |
| [`update_lead_change_request`](../api/app/agents/tools/lead_tools.py#L327) | **Non-calendar modes only.** When a customer wants to reschedule or cancel but the business isn't on the built-in calendar, the AI can't touch a real appointment — so this flags their existing lead as a change/cancel request for the owner to action. *(The name is opaque; a rename to something like `record_reschedule_or_cancel_request` is in BACKLOG — it's a code change touching the tool registry, the prompt, and the Vapi schema.)* |
| [`send_booking_link`](../api/app/agents/tools/messaging.py#L64) | Shares the owner's scheduling link (texts it on phone, pastes it in chat) |
| [`get_availability`](../api/app/agents/tools/booking_tools.py#L588) | **Calendar mode.** Returns open slots |
| [`create_booking`](../api/app/agents/tools/booking_tools.py#L1010) | **Calendar mode.** Books a real appointment on an accepted slot |
| [`reschedule_booking`](../api/app/agents/tools/booking_tools.py#L1329) | **Calendar mode.** Moves an existing booking to a new time (never use `create_booking` for this — it duplicates and leaves the original on the calendar) |
| [`cancel_booking`](../api/app/agents/tools/booking_tools.py#L1508) | **Calendar mode.** Cancels the customer's existing booking |
| [`handoff_to_human`](../api/app/agents/tools/messaging.py#L32) | Escalates to a person: marks the conversation "Needs human" (`escalation_status`), texts the owner, and returns a message for the agent to deliver. Repeat handoffs in the same conversation don't re-text the owner, except once when a callback number first arrives. In V1 this does **not** transfer the call — the agent just says a human will follow up |

Deep dive (the tool-selection mechanism, the ContextVar trick that lets
module-level tools reach the DB, the full memory model, and the phone vs. chat
differences): [ARCHITECTURE_DETAILS.md — Agent Runtime](ARCHITECTURE_DETAILS.md#agent-runtime).

## 6. Booking integration adapter

One Python interface, several implementations, so the agent's booking tools
don't care whether appointments live in our own tables or in Google Calendar.

**NativeCalendarAdapter (default):** availability and double-booking prevention
are enforced against our own `provider_availability` + `bookings` tables. No
external dependency — right for owner-operators who don't run a separate calendar
app.

**GoogleCalendarAdapter (V1, opt-in):** creates/updates/deletes a Google Calendar
event as bookings change, and listens for changes made in Google to keep both
sides in sync. Opt-in via Settings → Appointment Booking.

**Which adapter runs** is decided by a factory
([`api/app/adapters/booking/factory.py`](../api/app/adapters/booking/factory.py)):
if the business has an active `integrations` row for `google_calendar`, use
Google; otherwise use native. The `integrations` table is the single source of
truth — there's no separate flag to keep consistent.

**Two-way Google Calendar sync (how it works):**

```
 AVANSA                                    GOOGLE CALENDAR
 ──────                                    ───────────────
 create_booking()  ── events().insert() ──────────────►  new event
 reschedule()      ── events().patch()  ──────────────►  updated event
 cancel()          ── events().delete() ──────────────►  event deleted

 On OAuth connect, we ask Google to notify us of changes (events().watch()).
 POST /integrations/google/calendar-webhook  ◄── "something changed" ── Google
   ├─ fetch the changed events since last sync
   ├─ match event id → bookings.external_booking_id
   ├─ event cancelled  → booking.status = "cancelled"
   ├─ event time moved → booking.start_time / end_time updated
   └─ notification channel nearly expired → renew it (see below)
```

**Loop prevention:** the webhook writes directly to our DB and never calls the
adapter — otherwise our own change would push back to Google, which would notify
us again, forever.

**The "notification channel" and what expires.** When we connect, we call
`events().watch()`, which registers a *notification channel* — we're telling
Google "ping our webhook whenever this calendar changes." Google only honors that
registration for a limited time (**at most 7 days for a calendar**), then drops
the channel and stops pinging us. So what expires is the standing **subscription**
(the Google→Avansa push), not any single message. On each incoming ping we check
the channel's remaining life and, if under 2 days, ask Google for a fresh one — so
under normal calendar traffic it renews itself indefinitely, no cron job needed.

> **Renewal runs on a timer, not only on pings (since 2026-11-15).** The webhook
> handler renews a watch with <2 days left whenever a ping arrives, and the
> scheduler job `gcal_watch_renewal` (`app/services/calendar_jobs.py`) checks
> every watch every 12 hours and renews the same ones, so a quiet calendar or
> a channel that would have lapsed while our webhook was down still gets
> renewed. Startup books the first check if none is pending. A renewal Google
> refuses (revoked access) logs `gcal.watch_renewal.failed` and is retried on
> the next run. What remains: a change made while our webhook is down can lose
> that one notification, but the next ping re-pulls everything changed since
> the last sync (`updatedMin=last_sync_at`). Throughout, the Avansa→Google
> direction keeps working; only Google→Avansa depends on the watch.

**Reachability:** the Google→Avansa direction needs a public HTTPS `WEBHOOK_URL`
(in local dev, an `ngrok` tunnel); if it isn't set, Avansa→Google still works and
inbound sync is silently skipped.

**Connect/disconnect behavior:** connecting is forward-only (existing native
bookings aren't back-filled). Disconnecting stops the subscription, re-labels
upcoming bookings back to native, and leaves the Google events in place (Avansa
just stops managing them).

**Design decision — one Google Calendar per business (not one per provider).**
Today `Integration` is business-scoped (`UNIQUE(business_id, provider)`), and the
adapter writes every booking to that one calendar. A business with three
technicians shares one Google calendar; the per-provider hook
(`providers.calendar_external_id`) exists but is unused. We chose this for V1 and
will make **per-provider calendars an opt-in V1.5+**, because:

- **For:** the target customer is an owner-operator with 1–3 people who usually
  already runs one shared calendar; one calendar means one OAuth grant, one token,
  and **one** watch subscription to renew (the lapse problem above is bad enough
  once, not ×3); and multi-provider *assignment* already works internally via
  `provider_availability` + native bookings.
- **Against:** we can't see a technician's *personal* Google calendar, so a
  conflict they block there is invisible to us (only the shared business
  calendar is read, §7) — a real but bounded double-booking risk when the owner runs one
  shared calendar.
- **Per-provider (deferred):** accurate per-person free/busy and each tech's own
  calendar, at the cost of 3× the OAuth/subscription/onboarding complexity and a
  provider-scoped `Integration` rewrite — not worth it until a customer actually
  has multiple techs on separate calendars. A lighter **hybrid** (keep writing to
  one business calendar, but *read* each provider's free/busy read-only for
  conflict-checking) captures most of the correctness benefit; both are in BACKLOG.

The shared interface (V1.5 adds `HousecallProAdapter`; V2 adds
`Boulevard`/`Mindbody`):

```python
class BookingAdapter(ABC):
    def get_availability(self, request: AvailabilityRequest) -> list[Slot]: ...
    def create_booking(self, payload: BookingPayload) -> BookingResult: ...
    def reschedule_booking(self, id: str, payload: ReschedulePayload) -> BookingResult: ...
    def cancel_booking(self, id: str, reason: str) -> CancelResult: ...
    def get_booking(self, id: str) -> ExternalBooking: ...
    def sync_customer(self, customer: Customer) -> SyncResult: ...
    def handle_webhook(self, event: dict) -> WebhookResult: ...
```

→ Algorithm walkthrough + code:
[ARCHITECTURE_DETAILS.md — Availability Algorithm](ARCHITECTURE_DETAILS.md#availability-algorithm)

## 7. Scheduling logic (V1)

Deterministic, no optimization. A time slot is bookable if it: has no calendar
overlap, fits inside business hours, and respects a gap padded around each
existing booking. Inputs:

- Service duration (from the service catalog)
- The date range the customer asked about
- Each provider's working hours and existing bookings
- A per-business gap around appointments (owner-set,
  `settings_json.appointment_gap_min`, default 0; field-service businesses set
  ~20–30 min for travel)

V1.5: real drive-time gaps via the Google Maps Distance Matrix API, and a
minimum lead time so a slot can't be booked *right now* (see BACKLOG).

**What blocks a slot — and what doesn't (important).** Availability is computed
**per provider**, entirely from our own `bookings` + `provider_availability`
tables ([`native.py:63`](../api/app/adapters/booking/native.py#L63)):

- **A booking blocks only its own provider.** Each booking's busy window is keyed
  by `provider_id`, and the overlap check only looks at *that* provider's windows.
  So booking Provider A for 9am Sunday leaves Provider B **still bookable at 9am** —
  providers don't block each other. (A booking with no assigned provider blocks no
  one.)
- **A time block placed directly on the Google calendar blocks Avansa too
  (since 2026-11-15).** When Google Calendar is connected, every availability
  lookup (the AI's tool, the booking and reschedule re-checks, and the
  dashboard's `GET /availability`) reads the calendar's events for the window
  (`google_busy_windows` in `app/adapters/booking/google_calendar.py`) and
  drops slots that overlap them, **for every provider**: it's the business's
  calendar, so a block there is treated as the whole team's (the conservative
  reading, PRD §11). Skipped: Avansa's own booking events (their booking already
  blocks its provider; counting the event would block everyone else),
  cancelled events, events marked "free" (Google's default for all-day
  events), and invitations the owner declined. If Google can't be read
  (revoked access, outage), availability falls back to Avansa's own bookings
  and logs "Google busy lookup failed" at error level. Cost: one Google API
  call per lookup for connected businesses. A technician's *personal*
  calendar is still invisible (see the calendar-scope decision in §6).

## 8. Knowledge base (document search / "RAG")

**Status: Implemented.** "RAG" (retrieval-augmented generation) just means: before
answering, the agent searches the business's own documents and pastes the most
relevant snippets into its context, so it answers from the owner's real content
instead of guessing.

### 8.1. Ingestion pipeline (adding documents)

**Overview:** Documents (URLs, PDFs, plain text) flow through three stages:
1. **Fetch & extract** — download the content and parse it into text
2. **Chunk & embed** — split into searchable pieces and convert each to a numeric fingerprint
3. **Store** — save chunks and embeddings to `knowledge_chunks` with pgvector

All logic lives in [`api/app/services/knowledge_ingestion.py`](../api/app/services/knowledge_ingestion.py).

**Three source types:**

| Type | Storage | How to add |
|------|---------|-----------|
| `url` | `source_uri` holds the URL; fetched at ingest time | Owner pastes URL in Settings → Knowledge |
| `pdf` | `content` holds extracted text; `source_uri` holds filename | Owner uploads a PDF (extraction happens at upload) |
| `text` | `content` holds raw text; `source_uri` is NULL | Owner types or pastes text directly |

**URL crawling — two strategies** — [`api/app/services/knowledge_ingestion.py` lines 145–237](../api/app/services/knowledge_ingestion.py#L145):

When the owner supplies a URL, we offer three **crawl modes**:
- `exact` — ingest only that one URL
- `path` — BFS-crawl all pages whose path starts with the seed URL's path prefix
- `domain` — BFS-crawl all pages in the seed URL's domain

Discovery runs in priority order:

1. **Sitemap-first** — [`api/app/services/knowledge_ingestion.py` lines 240–308](../api/app/services/knowledge_ingestion.py#L240):
   Check `robots.txt` for a `Sitemap:` directive, then try common paths (`/sitemap.xml`, 
   `/sitemap_index.xml`, `/wp-sitemap.xml`). Parse the XML to extract `<loc>` URLs. 
   Handles both flat `<urlset>` and nested `<sitemapindex>` with one level of recursion. 
   If sitemaps are found and match the crawl mode, use them directly.

2. **HTML BFS fallback** — [`api/app/services/knowledge_ingestion.py` lines 202–236](../api/app/services/knowledge_ingestion.py#L202):
   If no sitemap exists or yields no matches, crawl `<a href>` links from the seed page 
   using BeautifulSoup. BFS visits pages, extracts new links, and filters by the crawl 
   mode until the limit is reached.

**Implementation details** — [`api/app/services/knowledge_ingestion.py` lines 145–237](../api/app/services/knowledge_ingestion.py#L145):

```python
async def _discover_pages(seed_url: str, mode: str, limit: int) -> list[tuple[str, str, str]]:
    """Discover pages matching mode, up to limit. Returns (url, title, text) tuples."""
    
    # Strategy 1: Sitemap (fast, if it exists)
    sitemap_urls = await _fetch_sitemap_urls(seed_domain, client)
    filtered = [u for u in sitemap_urls if _url_matches(u)]  # filter by crawl mode
    
    if filtered:
        # Fetch each matching URL, parse HTML, extract text
        for url in filtered[:limit]:
            r = await client.get(url, headers=_DEFAULT_HEADERS)
            title, text = _parse_html(r.text)
            results.append((url, title, text))
        return results
    
    # Strategy 2: BFS fallback (for sites without sitemaps)
    visited, queue = set(), deque([seed_url])
    while queue and len(results) < limit:
        url = queue.popleft()
        r = await client.get(url, headers=_DEFAULT_HEADERS)
        title, text = _parse_html(r.text)
        results.append((url, title, text))
        
        # Extract <a href> links for the next iteration
        soup = BeautifulSoup(r.text, "html.parser")
        for tag in soup.find_all("a", href=True):
            absolute = urljoin(url, tag["href"])
            if absolute not in visited and _url_matches(absolute):
                queue.append(absolute)
```

**HTTP client & headers** — [`api/app/services/knowledge_ingestion.py` lines 41, 164–171, 213–224, 340–344](../api/app/services/knowledge_ingestion.py#L41):
- Uses `httpx.AsyncClient` with 30-second timeout and `follow_redirects=True`
- Sets User-Agent: `"Avansa/1.0 (knowledge indexer)"` (line 41)
- Checks `content-type` header for `text/html` before parsing
- Raises on 4xx/5xx status codes

### 8.2. Text extraction & chunking

**HTML parsing** — [`api/app/services/knowledge_ingestion.py` lines 311–326](../api/app/services/knowledge_ingestion.py#L311):
BeautifulSoup + `html2text` to convert HTML to Markdown:
```python
def _parse_html(html: str) -> tuple[str, str]:
    """Extract (title, text) from HTML."""
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.string.strip() if soup.title else ""
    
    converter = html2text.HTML2Text()
    converter.ignore_links = True
    converter.ignore_images = True
    text = converter.handle(html)  # HTML → Markdown
    return title, text
```

**Text chunking** — [`api/app/services/knowledge_ingestion.py` lines 360–381](../api/app/services/knowledge_ingestion.py#L360):
- **Chunk size:** ~500 characters per chunk (set by `_CHUNK_SIZE`, line 38)
- **Overlap:** 50 characters between adjacent chunks (set by `_CHUNK_OVERLAP`, line 39)
- **Smart breaks:** splits at natural boundaries (`\n\n`, then `\n`, then `. `, then ` `)
  to avoid breaking mid-sentence

```python
def _split_text(text: str) -> list[str]:
    """Split text into overlapping chunks, breaking at natural boundaries."""
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = start + _CHUNK_SIZE  # 500 chars
        if end < len(text):
            # Find a natural break point (in priority order)
            for sep in ("\n\n", "\n", ". ", " "):
                pos = text.rfind(sep, start + _CHUNK_OVERLAP, end)
                if pos > start:
                    end = pos + len(sep)
                    break
        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)
        start = end - _CHUNK_OVERLAP  # 50-char overlap
    return chunks
```

### 8.3. Embedding & storage

**Embedding** — [`api/app/services/knowledge_ingestion.py` lines 384–392](../api/app/services/knowledge_ingestion.py#L384):
Each chunk is converted to a 1536-dimensional vector using OpenAI `text-embedding-3-small`:
```python
async def _embed(chunks: list[str]) -> list[list[float]]:
    if not chunks or not api_key:
        return []  # degrade gracefully if no key
    client = AsyncOpenAI(api_key=api_key)
    response = await client.embeddings.create(input=chunks, model="text-embedding-3-small")
    return [item.embedding for item in response.data]
```

**Storage** — [`api/app/services/knowledge_ingestion.py` lines 46–74](../api/app/services/knowledge_ingestion.py#L46):
Chunks and embeddings are stored in the `knowledge_chunks` table (which uses pgvector for
similarity search):
```python
async def ingest_source(source_id: UUID, db: AsyncSession) -> None:
    source = await db.get(KnowledgeSource, source_id)
    text = await _extract_text(source)
    
    chunks = _split_text(text)
    vectors = await _embed(chunks)
    
    for i, content in enumerate(chunks):
        db.add(KnowledgeChunk(
            source_id=source.id,
            content=content,
            embedding=vectors[i] if vectors else None,  # nullable if no key
            metadata_json={},                            # reserved for future use
        ))
    
    source.status = "indexed"
    await db.commit()
```

**Table schema** — [`api/app/models/__init__.py` lines 653–664](../api/app/models/__init__.py#L653):
```python
class KnowledgeChunk(Base, UUIDPKMixin, TimestampMixin):
    source_id: Mapped[UUID]                    # FK to KnowledgeSource
    content: Mapped[str]                       # the chunk text
    embedding: Mapped[list[float] | None]     # 1536-dim vector (nullable if no key)
    metadata_json: Mapped[dict[str, Any]]     # reserved for future use (currently empty)
```

**Metadata & labels:** Currently, `metadata_json` is stored but remains **empty** (`{}`).
The column exists for future use — potential future fields might include:
- **Section/heading** — the chunk's location within its source (for better context)
- **Confidence score** — quality or relevance confidence (if added to ingestion)
- **Source type** — `url` / `pdf` / `text` (currently redundant with `knowledge_sources.source_type`)
- **Language** — if multi-language support is added

Today, search results include source metadata via a join to `knowledge_sources` (URL, title,
created date) rather than per-chunk metadata.

**Degradation without embeddings:** If `OPENAI_API_KEY` is unset (local dev), chunks are
still stored but `embedding` is NULL. Search degrades gracefully — queries fall back to
text search instead of vector similarity.

### 8.4. The RAG flow (storage & retrieval)

#### **How the LLM decides to retrieve (the decision mechanism):**

The **LLM decides when to call `search_knowledge`** through two layers:

1. **System prompt guidance** — [`api/app/agents/config/templates/concierge.j2` lines 43–45, 72, 113](../api/app/agents/config/templates/concierge.j2#L43):
   
   The prompt explicitly tells the LLM when to use the tool:
   ```
   "When a customer asks about service areas, locations, specific projects, 
    pricing details, warranties, policies, equipment details, or other 
    factual business context, call search_knowledge first."
   ```

2. **Available tools list** — [`api/app/agents/graph.py` lines 418–422](../api/app/agents/graph.py#L418):
   
   The agent is built with `get_tools(mode=mode)`, which returns a list of tools 
   the LLM can call. `search_knowledge` is one of them (always available, unless 
   knowledge base is empty):
   
   ```python
   agent = create_react_agent(
       model=_build_llm(),
       tools=get_tools(mode=mode),    # includes search_knowledge
       prompt=system_prompt,           # includes when-to-use guidance above
   )
   ```

**The flow:**

```
┌────────────────────────────────────────────┐
│ STEP 1: LLM reads the system prompt        │
│ (concierge.j2, lines 43–45 + 113)         │
│                                            │
│ "Use search_knowledge when customer asks  │
│  about: service areas, locations,         │
│  projects, pricing, warranties,           │
│  policies, equipment, FAQs, etc."         │
└────────────┬───────────────────────────────┘
             │
             ▼
┌────────────────────────────────────────────┐
│ STEP 2: LLM reads customer message         │
│ "What's your service area?"                │
│                                            │
│ LLM thinks: "Customer asked about          │
│  service area → this matches the prompt's  │
│  trigger for search_knowledge"             │
└────────────┬───────────────────────────────┘
             │
             ▼
┌────────────────────────────────────────────┐
│ STEP 3: LLM decides to call tool           │
│ (based on ReAct reasoning)                 │
│                                            │
│ → Decision: Call search_knowledge          │
│   with query="service area"                │
└────────────┬───────────────────────────────┘
```

**Example — when search_knowledge is called:**
```
Customer: "Do you serve Redmond?"

LLM reads system prompt line 113:
  "When customer asks about locations → call search_knowledge"

Customer's question contains "Redmond" (a location).
Match found. → LLM calls search_knowledge(query="Redmond service area")
```

**Example — when it's NOT called:**
```
Customer: "What time do you open tomorrow?"

LLM reads system prompt lines 43–45:
  "search_knowledge is for: service areas, locations, projects, 
   pricing details, warranties, policies, equipment, FAQs"

Customer asked about: opening hours (not in the list above)
→ LLM has the opening hours in the system prompt's 
  "Business hours" section (structured data).
→ No search_knowledge call needed. LLM answers directly from 
  the system prompt.
```

**Owner can disable knowledge base entirely** — [`api/app/agents/__init__.py`](../api/app/agents/__init__.py):

The agent config row has a `uses_knowledge_base` boolean flag (set in Settings → 
Concierge Agent → "Uses knowledge base?"). If `False`, the system prompt is rendered 
*without* the search_knowledge instructions and guidance, so the LLM never considers 
calling it. The tool itself is still available in `get_tools()` (for safety), but 
the prompt removes all guidance on when to use it, so the LLM won't decide to call it.

---

**RAG pipeline — two paths:** store (ingestion) and retrieve (query-time).

#### **Store path (when owner adds a document):**

```
┌─────────────────────────────────────────────────────────────────────┐
│ 1. OWNER adds document                                              │
│    Settings → Knowledge → "Add URL" / "Upload PDF" / "Paste text"   │
│    POST /api/v1/knowledge                                           │
└───────────────────────────┬─────────────────────────────────────────┘
                            │
                            ▼
        ┌───────────────────────────────────────┐
        │ 2. FETCH & EXTRACT (if URL)           │
        │ httpx GET with sitemap-first strategy │
        │ OR upload file to local storage        │
        │ Extract text with BeautifulSoup/html… │
        └───────────────────┬───────────────────┘
                            │
                            ▼
        ┌───────────────────────────────────────┐
        │ 3. SPLIT INTO CHUNKS                  │
        │ ~500 char chunks, 50 char overlap     │
        │ Break at natural boundaries            │
        │ (_split_text)                         │
        └───────────────────┬───────────────────┘
                            │
                            ▼
        ┌───────────────────────────────────────┐
        │ 4. EMBED CHUNKS                       │
        │ OpenAI text-embedding-3-small         │
        │ 1536-dimensional vectors              │
        │ (or skip if no API key)                │
        └───────────────────┬───────────────────┘
                            │
                            ▼
        ┌───────────────────────────────────────┐
        │ 5. STORE IN POSTGRES                  │
        │ knowledge_chunks (content + embedding)│
        │ + knowledge_sources (metadata)        │
        │ indexed with pgvector                 │
        └───────────────────┬───────────────────┘
                            │
                            ▼
        ┌───────────────────────────────────────┐
        │ 6. MARK INDEXED                       │
        │ source.status = "indexed"             │
        │ Ready for search                       │
        └───────────────────────────────────────┘
```

**Code:** [`api/app/services/knowledge_ingestion.py` lines 46–74](../api/app/services/knowledge_ingestion.py#L46)
(ingest_source), with chunking at [lines 360–381](../api/app/services/knowledge_ingestion.py#L360)
and embedding at [lines 384–392](../api/app/services/knowledge_ingestion.py#L384).

---

#### **Retrieve path (during a conversation):**

The **LLM decides when to call `search_knowledge`** by reading:
1. The customer's question
2. The **system prompt** (which contains explicit instructions on when to use it)
3. The available tools list

```
┌─────────────────────────────────────────────────────────────────────┐
│ AGENT RUNS ReAct LOOP (§5.1)                                        │
│                                                                     │
│ 1. REASON: LLM reads customer query + system prompt:               │
│    "When customer asks about service areas, locations, specific    │
│     projects, pricing, warranties, policies, equipment details,   │
│     or other factual business context → call search_knowledge"    │
│    Customer asked: "What's your service area?"                     │
│    → LLM decides: "Call search_knowledge(query='service area')"   │
└────────────────────┬────────────────────────────────────────────────┘
                     │
                     ▼
        ┌──────────────────────────────────────────┐
        │ 1. AGENT CALLS search_knowledge TOOL     │
        │    query="service area"                  │
        │    [`api/app/agents/tools/               │
        │     search_knowledge.py` line 52]        │
        └──────────────┬───────────────────────────┘
                       │
                       ▼
        ┌──────────────────────────────────────────┐
        │ 2. EMBED THE QUERY                       │
        │    Same model as store:                  │
        │    text-embedding-3-small                │
        │    → 1536-dimensional vector             │
        │    (line 68)                             │
        └──────────────┬───────────────────────────┘
                       │
                       ▼
        ┌──────────────────────────────────────────┐
        │ 3. PGVECTOR COSINE SEARCH                │
        │    SELECT * FROM knowledge_chunks        │
        │    ORDER BY embedding <=> query_vector   │
        │    LIMIT 5                               │
        │    (lines 76–90)                         │
        │                                          │
        │    • Chunks WITH embeddings ranked first │
        │    • Chunks WITHOUT embeddings (no key)  │
        │      appended at end (graceful fallback) │
        └──────────────┬───────────────────────────┘
                       │
                       ▼
        ┌──────────────────────────────────────────┐
        │ 4. FORMAT RESULTS FOR LLM                │
        │    Top 5 chunks + explicit instructions:│
        │    "These are closest matches,          │
        │     not necessarily answers.            │
        │     If none answers the question,       │
        │     do not guess or make up info."      │
        │    (lines 118–128)                       │
        └──────────────┬───────────────────────────┘
                       │
                       ▼
        ┌──────────────────────────────────────────┐
        │ 5. RETURN TO AGENT                       │
        │    Tool output becomes part of the       │
        │    message passed back to LLM            │
        │                                          │
        │    OBSERVE: LLM reads chunks +           │
        │    instructions, decides whether to      │
        │    answer or ask for follow-up           │
        └──────────────┬───────────────────────────┘
                       │
                       ▼
        ┌──────────────────────────────────────────┐
        │ 6. LLM GENERATES RESPONSE                │
        │    Uses the knowledge base results       │
        │    (constrained by instructions)        │
        │                                          │
        │    → Reply sent to customer              │
        └──────────────────────────────────────────┘
```

**Code:** [`api/app/agents/tools/search_knowledge.py` lines 29–142](../api/app/agents/tools/search_knowledge.py#L29)

---

#### **Concrete RAG example:**

**Store:**
```
Owner adds: "FAQ.html" from their website

TEXT EXTRACTED:
  "Q: What's your service area?
   A: We service Bellevue, Redmond, Kirkland, and surrounding areas.
   
   Q: What's the cost?
   A: Service calls start at $150. Repair costs vary by job.
   
   Q: Do you offer emergency service?
   A: Yes, 24/7 emergency line available."

CHUNKS (3 created):
  Chunk 1: "Q: What's your service area? A: We service Bellevue, Redmond, 
            Kirkland, and surrounding areas."
            → embedding: [0.001, -0.045, 0.032, ...]  (1536 dims)
  
  Chunk 2: "Q: What's the cost? A: Service calls start at $150. 
            Repair costs vary by job."
            → embedding: [0.012, -0.051, 0.028, ...]
  
  Chunk 3: "Q: Do you offer emergency service? A: Yes, 24/7 emergency 
            line available."
            → embedding: [0.008, -0.039, 0.041, ...]

STORED:
  knowledge_sources: { id: "ks_123", name: "FAQ", source_uri: 
                       "https://example.com/faq", status: "indexed" }
  
  knowledge_chunks (3 rows): { source_id: "ks_123", content: "...", 
                               embedding: [...], metadata_json: {} }
```

**Retrieve:**
```
Customer: "Where do you work?"

1. LLM (in ReAct loop): "This is about service area → call search_knowledge"

2. Agent calls: search_knowledge(query="where do you work service area")

3. Query embedded: [0.003, -0.047, 0.031, ...] (same 1536-dim space)

4. Cosine similarity scored:
   Chunk 1: 0.92  ← BEST (talks about service area)
   Chunk 2: 0.34  (talks about cost, not area)
   Chunk 3: 0.45  (talks about hours, not area)

5. Top 5 returned (only 3 exist): [Chunk 1, Chunk 3, Chunk 2]
                                  (by similarity)

6. Tool returns formatted text to LLM:
   "Knowledge base results. [These are closest matches...]
    
    Q: What's your service area? A: We service Bellevue, Redmond, 
    Kirkland, and surrounding areas.
    
    [other chunks...]"

7. LLM reads and responds:
   "We service Bellevue, Redmond, Kirkland, and the surrounding areas.
    We also offer 24/7 emergency service."
```

**Why no reranking?**

We use **only cosine similarity ranking** (no multi-stage reranker). Why:

- **Latency vs. gain:** Reranking (e.g., cross-encoder) adds 100–500ms and cost for 
  modest accuracy gains on typical service-business FAQs.
- **Defense in depth works better:** The tool explicitly tells the LLM: "These are 
  closest matches, not necessarily answers. If none answers, do not guess." This 
  constraint prevents hallucination better than a reranker (confirmed by evals — 
  reranker errors still cause hallucination if the LLM isn't constrained).
- **Works well for service businesses:** Semantic similarity handles FAQs well — the 
  top 5 chunks are almost always relevant for typical questions.
- **V1.5 candidate:** If retrieval speed becomes an issue, reranking via a lightweight 
  cross-encoder could be added without changing the rest of this flow.

### 8.5. Conflict resolution (structured data vs. knowledge base)

**When DB data conflicts with knowledge base results, DB data wins.**

The **three tiers of authority** (defined in the system prompt):

| Tier | Source | Examples | Overridable? |
|------|--------|----------|--------------|
| 1 | **Database (authoritative)** | Service names, durations, prices, business hours, contact phone | **Never** |
| 2 | **Knowledge base (supplemental)** | Service areas, FAQs, warranties, equipment, pricing details not in Services | Only if doesn't conflict with Tier 1 |
| 3 | **None (never allowed)** | Made-up contact info, addresses, phone numbers | **Always forbidden** |

**Enforced in two places:**

**1. System prompt** — [`concierge.j2` lines 40–45](../api/app/agents/config/templates/concierge.j2#L40):

```
# Source priority
- The Services offered section above is authoritative for service names, 
  service durations, and service price ranges.
- The Business hours section above is authoritative for regular business hours.
- Use search_knowledge for additional business-specific details, including 
  service areas, cities served, project examples, FAQs, policies, warranties...
- If search_knowledge conflicts with the Services offered or Business hours 
  sections, follow the structured Services offered / Business hours data and 
  do not repeat conflicting knowledge-base values.
```

**2. Search tool output** — [`search_knowledge.py` lines 118–125](../api/app/agents/tools/search_knowledge.py#L118):

When knowledge base results are returned to the LLM, the tool prepends:

```python
output = (
    "Knowledge base results. Treat these as supplemental context; "
    "structured service names, service durations, service price ranges, "
    "and regular business hours from the system prompt take precedence "
    "if there is any conflict..."
)
```

**Concrete examples:**

| Scenario | Owner sets | FAQ says | Customer asks | LLM answers | Winner |
|----------|-----------|---------|---------------|------------|--------|
| Hours conflict | 9am–5pm | 24/7 service | "Can you help at 8pm?" | "We're open 9–5" | DB (Tier 1) |
| Warranty (no conflict) | (not in Services) | 5-yr warranty | "What's the warranty?" | "5-year coverage" | KB (Tier 2) |
| Price conflict | $150–300 | $100 service call | "How much?" | "$150–300" | DB (Tier 1) |
| Service area (no conflict) | (not in Services) | We serve Seattle area | "Do you cover my zip?" | "We serve Seattle area" | KB (Tier 2) |

**Why two-layer enforcement?**

1. **System prompt (before the call)** — LLM knows the rule upfront
2. **Tool output (at call time)** — LLM is reminded when knowledge base results arrive

This prevents the LLM from accidentally trusting stale or conflicting knowledge base 
content over the owner's authoritative settings.

**Owner responsibility:** Keep prices and hours only in Settings (database). Don't 
duplicate them in knowledge base documents—if they drift, Settings always wins, which 
could confuse customers reading what the owner uploaded.

### 8.6. What the knowledge base is *not* for

Structured facts — service names, prices, durations, business hours — come from
database tables (the service catalog and settings), not from document search. The
knowledge base is for things that don't have a structured home: FAQs, policies,
service-area details, warranties, past projects, and service-specific fine print.

The golden rule: **keep prices and hours only in Settings, never duplicate them in documents.**

### 8.7. Dependencies

| Package | Purpose |
|---------|---------|
| `httpx` | Async HTTP client for fetching pages (includes redirects, timeouts) |
| `BeautifulSoup4` | HTML parsing and `<a href>` extraction |
| `html2text` | Convert HTML to readable Markdown text |
| `pdfplumber` | Extract text from PDFs (happens at upload, not ingest) |
| `openai` (SDK) | Embed chunks with `text-embedding-3-small` |
| `pgvector` (Postgres extension) | Store and search 1536-dim embeddings |

## 9. Voice and telephony (Vapi)

Vapi answers the phone, converts speech to text, runs the LLM, and speaks the
reply — calling our webhook whenever the agent needs a tool.

**How a business's existing number reaches the AI (V1).** Avansa provisions a
phone number for each business (the "AI line"; see "Business phone numbers live in
Twilio" below). Businesses rarely want to change their number,
so the connection is done with **carrier call forwarding**, configured on the
owner's side — not with app code (which is why there's no "forwarding" logic in
the backend):

| Mode | How it's set up | Status |
|---|---|---|
| **AI-first** | Owner forwards *all* calls to the AI line (or hands out the AI line directly). Vapi always answers. | ✅ V1 |
| **Human-first with fallback** | Owner sets **conditional** forwarding on their carrier — ring the owner first, and only roll over to the AI line on no-answer/busy. The customer gets a human when the owner is free, the AI otherwise. Setup is per-carrier star-codes; Avansa gives a guide at onboarding. (PRD §8.8) | ✅ V1 (telephony config, not app code) |
| **Missed-call recovery** | If a forwarded call is missed, auto-text the caller to win the lead back. | ⏳ V1.5 (not wired) |
| **Human takeover mid-call** | Transfer a live call to the owner. | ⏳ V1.5 (not built) |

### Business phone numbers live in Twilio

Each AI line is a local number **we buy in Twilio** and **import into Vapi**
(`provider: "twilio"`); Vapi only answers it. We don't use Vapi's free numbers:

- **Portability.** Free Vapi numbers sit on Vapi's own carrier accounts and can't
  be ported out. Once a business prints its AI line on its website and cards, it
  must be able to keep that number if we, or it, ever change provider.
- **Outbound.** Free Vapi numbers are inbound only. V1.5 missed-call recovery
  texts the caller back from the business's own number.
- **Scale.** Vapi gives each org only a handful of free numbers and refuses the
  next one, so onboarding would stop at the cap.
- **One account.** Billing, porting and texting registration for every number
  stay in one place we control. Cost: about $1.15 a month per local number,
  plus Twilio's per-minute charge on top of Vapi's.

**Where.** The **Avansa Front Office** Twilio subaccount holds the business
numbers *and* the shared texting number (`TWILIO_FROM_NUMBER`). One pair of
credentials (`TWILIO_ACCOUNT_SID` / `TWILIO_AUTH_TOKEN`) serves both. It's a
subaccount of the main Avansa Twilio account, which also holds the personal
Avansa Assistant's numbers; keeping them apart means the credentials Vapi
holds can't touch the Assistant's numbers, and Front Office billing is its own
line. Vapi stores the subaccount's auth token on every imported number, so
**rotating that token breaks inbound calls** until each Vapi number is updated
with the new one.

**Provisioning** ([`POST /api/v1/agents/provision-phone`](../api/app/api/v1/agents.py),
the Settings → "Get Your AI Phone Number" button, and `scripts/provision_phones.py`,
all via [`app/services/phone_numbers.py`](../api/app/services/phone_numbers.py)):

1. Search Twilio for a local number in the requested area code, else the
   business phone's area code; if none is left, within 50 miles of the
   business phone (neighbouring codes). Never an arbitrary US number — the
   request fails with a 409 instead.
2. Buy it, named `Avansa <env> <business_id>` in Twilio (e.g. `Avansa prod
   2222…`). The environment is in the name because dev and prod share the
   subaccount and the seeded demo businesses have the same ids in both.
3. Import it into Vapi with `smsEnabled: false` (Vapi leaves the number's
   texting webhook alone; inbound SMS must reach our `/sms/inbound` once these
   numbers text) and link the business's assistant.
4. Save `vapi_phone_number` (E.164), `vapi_phone_number_id` and
   `twilio_phone_number_sid` in the business settings. Only all three
   together count as provisioned.

It's idempotent, so a retry never buys twice: the business row is locked for
the request, Twilio is checked for a number already named for the business
before buying (covers a purchase whose DB write was lost), and Vapi is checked
for the number before importing.

**Releasing** (admin page → "AI line" → Release; `POST /api/v1/admin/businesses/{id}/release-phone`):
delete the number in Vapi (calls stop), release it at Twilio (billing stops),
clear the three settings. The business keeps web chat and everything else.
Deleting in Vapi alone doesn't reliably release a Twilio number, so both
happen. A released number can be bought by anyone. Full business offboarding
(data, logins, integrations) is a separate, not-yet-built flow that will call
this as its phone step.

Full number port-in (a business moving its existing number to us): V1.1.

→ Webhook flow + sequence diagrams:
[ARCHITECTURE_DETAILS.md — Vapi Webhook Flow](ARCHITECTURE_DETAILS.md#vapi-webhook-flow)

## 10. API surface (FastAPI, all under `/api/v1`)

| Group | Endpoints (with a note where the name isn't self-evident) |
|---|---|
| Overview | `GET /overview` — dashboard counts |
| Business | `GET /business`, `PATCH /business` |
| Inbox | `GET /conversations`, `GET /conversations/{id}` — the detail call also **scores sentiment lazily** if it's missing or stale (see §11); the write is idempotent and its failure is swallowed, so it can never break the inbox |
| Leads | `GET /leads`, `POST /leads`, `PATCH /leads/{id}` (a `stage` change goes through `record_lead_outcome`: Lost needs a `lost_reason`, Completed marks its started bookings completed; `PATCH /bookings/{id}` with status completed marks the lead Completed) |
| Contacts | `GET /contacts` (search `q`, `stage`, `customers_only`, `sort`, paging; returns chip counts), `GET /contacts/{id}` (conversations, leads, bookings, edit history), `PATCH /contacts/{id}` (owner or staff; recorded), `DELETE /contacts/{id}` (owner only; 409 while an upcoming booking exists); `filtered=true` lists the hidden contacts, `quote_waiting=true` lists quotes with no answer for 2+ days, `POST /contacts/{id}/confirm-real` un-hides one; `POST /contacts/{id}/merge` (owner; folds a duplicate in, field by field); `POST /contacts/import/preview` and `POST /contacts/import` (owner; multipart CSV + column `mapping`; the import needs `confirmed=true`); `GET /contacts/export` (owner; the list's filters, every page, as `text/csv`; `app/services/contact_export.py`) |
| Bookings | `GET /bookings`, `POST /bookings`, `POST /bookings/{id}/cancel` · `/reschedule` · `/resync` (retry a failed Google sync) |
| Availability | `GET /availability` — open slots for a service + date range |
| Calendar | `GET /calendar?start_date=&end_date=` — the dashboard calendar: non-cancelled bookings overlapping business-local days (at most 42), plus the connected Google Calendar's other events, read-only (`google.status` is `not_connected` / `ok` / `error`, so a failed Google read still returns bookings) |
| Followups | `GET /followups`, `POST /followups/{id}/approve` · `/dismiss` · `/mark-sent` |
| Chat (web widget) | `GET /chat/config` — public widget config (the greeting/opening message shown before the visitor types); `POST /chat/message` — one chat turn. Anyone can call it, so `app/services/chat_limits.py` caps what the AI answers: 2,000 characters a message, 50 customer messages a chat, 500 a day per business. Past a cap the customer gets a fixed reply with the business's phone number and a 911 line, at no AI cost |
| Agents (authoring) | `GET /agents`, `PATCH /agents/{id}`, `POST /agents/deploy`, `/provision-phone`; `GET /agents/preview/system-prompt` and `/preview/vapi-assistant` (the `*` = those two — they render the exact chat prompt / voice-assistant config without any external call) |
| Services / Providers | `GET`/`POST`/`PATCH /services`, `/providers` |
| Knowledge | `GET`/`POST /knowledge` (list / add one source), `DELETE /knowledge/{id}`; `POST /knowledge/discover` — crawl a site to *preview* the sub-pages it would ingest (no data saved), then `POST /knowledge/crawl-batch` ingests the selected pages |
| Integrations | `GET /integrations/google/auth-url` — returns the Google sign-in (OAuth consent) URL that starts the Calendar connect flow; `GET /integrations/google/callback` (OAuth return); `POST /integrations/google/calendar-webhook` (Google change notifications); `DELETE /integrations/google` (disconnect) |
| Voice (Vapi) | `POST /vapi/webhook` — one handler routes on Vapi's message type (assistant-request, tool-calls, end-of-call-report, status-update). Auth via shared secret or HMAC signature; see [vapi-setup.md](vapi-setup.md) |
| Campaigns | Owner only: `GET /campaigns`, `GET`/`PUT /campaigns/settings` (mailing address, pause state, email ready), `POST /campaigns/preview` (counts), `POST /campaigns/draft` (AI copy), `POST /campaigns` (create + start; 409 with the reason when it can't), `GET /campaigns/{id}`, `POST /campaigns/{id}/pause` · `/resume` |
| Email (customers) | `GET`/`POST /email/unsubscribe?token=` (public; signed link, one-click POST), `POST /email/inbound` and `POST /email/events` (Resend webhooks, Svix-signed, 503 until set up), `POST /email/conversations/{id}/send-draft` · `/discard-draft`, `GET`/`PUT /email/settings` (approval on/off; PUT owner only) |
| SMS (Twilio) | `POST /sms/inbound` — STOP/HELP/START compliance keywords only (no agent conversation) |
| Me | `GET /me` — the currently logged-in user + their business ("who am I / my session") |
| Team | `GET /team/users` (list staff), `POST /team/users` (invite), `DELETE /team/users/{id}` (remove) |
| Admin (Avansa platform staff) | `GET /admin/businesses` (list all), `POST /admin/businesses` (create), `POST /admin/businesses/{id}/invite-owner`, `POST /admin/businesses/{id}/release-phone` (release the AI line; see §9) — cross-tenant tools for us, not for business owners |

## 11. Security, privacy, observability & evaluation

### Security & privacy
- **Tenant isolation** by `business_id` on every table and every query.
- **Encrypted secrets** for integrations (Vapi, Twilio, Google OAuth tokens) via
  Railway/Vercel environment variables and Supabase.
- **Transcript retention:** the policy is to keep only text transcripts (never raw
  call audio) and delete them after 7 days. Audio is already never stored; the
  **7-day auto-delete job is not yet built** (V1.5), so transcripts are currently
  kept indefinitely — see [OPERATIONS.md](OPERATIONS.md).
- **No HIPAA scope in V1** — healthcare verticals are out until a compliance mode
  exists. Legal verticals (V2) add conflict-check fields and disclaimers.

### Observability (what we can see today)
- **Audit trail:** every tool the agent uses is recorded in `tool_logs`
  (name, inputs, outputs, error). This is the durable record of what the AI did.
  There is **no viewer UI yet** — logs are read via SQL. Building one is small
  (one read endpoint + one dashboard page, since the data already exists — roughly
  1–2 days) and high-value for debugging and demos, so it's near the top of
  [BACKLOG.md](BACKLOG.md).
- **Application logs:** structured logs to the terminal in dev and to Railway in
  production. Full details, plus a "how to debug a bad conversation" runbook, are
  in [OPERATIONS.md](OPERATIONS.md).

### Conversation sentiment (V1)

`tool_logs` records *what the agent did*; sentiment records *how the customer
felt*. An owner can't read every transcript, so each conversation gets a
sentiment read — a label, a 0–100 score, and one sentence naming the moment that
drove it ([`api/app/agents/sentiment.py`](../api/app/agents/sentiment.py)).

**Three labels, one question: how did the customer feel.**

| Label | Means |
|---|---|
| `positive` | Got what they needed |
| `neutral` | Transactional, no strong signal |
| `negative` | Unhappy by the end, whatever the cause |

An earlier version carried a fourth label, `frustrated`, meaning "the agent
handled them badly" — a second question loaded onto the same axis, which is
why the prompt needed several paragraphs to arbitrate the boundary (~80 of 90
unhappy conversations got labelled `frustrated` under the first wording; a
rewrite requiring evidence in the customer's own messages brought that to 8).
**That question moved to a separate, explicit state as of 2026-09-26 —
[conversation escalation](#conversation-escalation-v1) below — rather than
being inferred from a sentiment label.** Sentiment now answers only how the
customer felt; whether someone needs to call them back is escalation's job.

**When it runs.** Eagerly at end-of-call for phone (`api/app/api/v1/vapi.py`,
alongside the lead summary), and lazily on `GET /conversations/{id}` for chat,
gated on freshness: it rescores when nothing is stored, when the stored
`prompt_version` doesn't match the current scoring prompt, or when a message is
newer than the stored read. Chat still has no "conversation ended" event (§5),
so opening the thread is its only reliable trigger. The freshness rule is also
what handles a customer who books happily and *then* sours — the later
messages invalidate the earlier score.

**Deliberate V1 limits**, all in [BACKLOG.md](BACKLOG.md):

- Cached in `conversations.state_json`, not its own column — so it **can't be
  filtered, sorted, or aggregated**. Promoting it is queued alongside the
  Overview KPI tile that would actually consume it.
- Chat's badge can still be stale until someone opens the thread (phone is
  covered by the eager end-of-call scoring above).
- One score for the whole conversation, so "rough start, ended happy" and
  "booked, then soured" can land on the same number. A `trajectory` field is the
  queued fix.

Scoring uses `background_model` (§1), a surface separate from chat and voice so
it can be tuned for cost without touching either.

### Conversation escalation (V1)

Answers a different question from sentiment: *does a human need to get back to
this customer.* Four columns on `conversations` — `escalation_status`
(`None | needs_review | handled`), `escalation_trigger`
(`customer_requested | agent_judgment | emergency`), `escalation_reason` (free
text, display only), `escalation_handled_at` — written live during the
conversation, not inferred after the fact, by `handoff_to_human` or by
`create_lead` when the job is an emergency. Both go through one service,
`app/services/escalation.py` (`open_escalation`), which owns the fields and the
alert.

Real columns, not `state_json`, from day one — unlike sentiment, this needed to
be filterable and countable immediately: the Inbox's "Needs human" filter and
badge are the whole point of the feature. An owner clears it with "Mark
handled"; a *fresh* escalation on an already-handled conversation reopens it
(`escalation_status` back to `needs_review`, `escalation_handled_at` cleared) —
a new problem, not a continuation of a resolved one.

Deliberately **not** a `conversations.status` value: `status` is the
phone-session lifecycle field, overwritten with `"closed"` at end of call,
which would erase an escalation seconds after the most common case — a handoff
at the end of a phone call.

Who to call back: with a name **and** phone, `handoff_to_human` links a
`Customer` (deduped by phone). With a name but no phone, no `Customer` can be
created, so the name goes on `conversations.captured_name` — a display-only
fallback that `Conversation.customer_name` uses when no `Customer` is linked, so
the Inbox shows "Tom" rather than "Unknown customer". A linked Customer's name
always wins. And with no phone at all, the tool tells the agent not to promise a
follow-up, since nobody could make one.

**Emergencies** (shipped 2026-11-08, `docs/plans/escalation.md` Phase 1). What
counts as one comes from `app/agents/emergency.py`: universal rules ("someone is
in danger: call 911") plus the business's own `settings_json.emergency_rules`
or, without that key, its vertical's defaults (data keyed by `Business.vertical`,
matched ignoring case and underscores). Each rule can carry fixed safety words
the agent reads verbatim; the model never improvises safety advice. They render
into the prompt's **Emergencies** section: confirm with one question, read the
safety words, get a callback number, escalate with trigger `emergency` (or
`create_lead` with urgency `emergency`, which escalates instead of sending the
lead alert). The alert starts `URGENT -`. The customer is never promised a time.

**One alert per open escalation.** `open_escalation` sends nothing when the
conversation is already open, except when it's upgraded to an emergency. A
customer (matched by their linked `Customer`) who already has an open
escalation on another conversation gets a short "called again" note instead of
a full alert.

**Email fallback** (backlog #34). For escalations only (`FALLBACK_EVENTS`), when
the text can't reach the owner (no alert phone set, a send-time failure, or a
Twilio `failed`/`undelivered` callback), `owner_notifications` emails the same
alert to the business's `role="owner"` logins through `app/services/email.py`
(Resend over httpx; a no-op until `RESEND_API_KEY` and `EMAIL_FROM` are set) and
records `fallback_*` fields on the trace entry, shown on the conversation page.

**Claiming, re-alerts and after-hours holding** (Phase 2.2, 2026-11-08). Each
person's escalation text or email ends with their own "Take it:" link,
`{FRONTEND_BASE_URL}/c/<token>` (`app/services/claims.py`; table
`escalation_claim_links` keeps only a SHA-256 of the 32-byte token; a link
works while the escalation is open, at most 7 days). The public page
(`web/app/app/c/[token]`, API `GET/POST /api/v1/claims/{token}`) shows the
customer, a Call button and the last few messages, but only while the
escalation is open. Tapping Call also claims (the page posts the claim with
`keepalive` as the dialer opens; `web/app/lib/claim-on-call.ts`) while
nobody has it. "I'll take it" is one conditional UPDATE, so exactly one
person wins (`conversations.escalation_claimed_by/_at/_via`), and everyone
else who was alerted gets "Tom is handling Jane Doe". The Inbox shows the
claim. `open_escalation` schedules one re-alert 10 minutes later (scheduler
kind `escalation_realert`, skipped if claimed or handled). After hours
(`app/services/business_hours.py`; unreadable hours count as open), a
non-emergency is emailed now and its texts are held until opening (kind
`escalation_held_alert`); emergencies always text now. A fresh escalation
clears an old claim; an emergency upgrade keeps it.

**Deliberate V1 limit:** only the live tools set this. A conversation the agent
should have escalated but didn't — it judged wrong over the whole arc, the
customer abandoned mid-call, or it promised a follow-up in prose without
calling the tool — goes unflagged. A post-hoc reviewer pass (one more field on
the existing sentiment call) is queued in [BACKLOG.md](BACKLOG.md) to catch
these; it is also what would restore the signal the removed `frustrated`
sentiment label used to carry.

### Scheduled jobs

*Work that has to happen later than the request that causes it:* re-alerting
an unclaimed escalation, holding an after-hours text until opening, appointment
reminders, the 7-day transcript purge.

- **How it runs.** `app/services/scheduler.py`: each job is a `scheduled_tasks`
  row (`kind`, `run_at` in UTC, `payload`, `status`). `run_forever`, started by
  the app's lifespan, wakes every 30s and runs due rows oldest first, at most
  20 per wake-up. A row is claimed (`running`) and committed before its handler
  runs, with `FOR UPDATE SKIP LOCKED`, so it never runs twice.
- **Adding a job.** The owning module calls `scheduler.register(kind, handler)`
  at import, and `scheduler.schedule(db, kind, run_at, payload, business_id)`
  in the same transaction as whatever causes it. The handler re-checks at run
  time that the job still applies (the escalation may be claimed by then) and
  returns `Outcome("done" | "skipped", note)`, so nothing needs cancelling.
- **Registered jobs.** `escalation_realert`, `escalation_held_alert`
  (`escalation_jobs.py`), the Google Calendar watch renewal (`calendar_jobs.py`),
  `send_campaign_batch` (`campaigns.py`: 50 emails per run, a minute apart,
  only 9am–8pm business time; not re-run after a restart, so nobody is
  emailed twice; the owner resumes), and `classify_chat_caller_type` (`caller_type_jobs.py`: one pending task per
  web chat, run 30 minutes after its last message; it moves itself if the
  visitor wrote again).
- **Restarts.** Jobs that came due while the API was down run on the next
  check. A job cut off mid-run is marked `lost` (logged as an error) and never
  retried, because a text may already have gone out. A kind registered
  `rerun_if_cut_off=True`, which calls `note_committed` with its first
  effect, runs again instead if it hadn't done anything yet.
- **One process.** Only the API process serving traffic runs the loop
  (`SCHEDULER_ENABLED`; off in tests). A second process's startup would mark
  the first one's running job as lost.
- **Why this and not Inngest, Railway cron or pg_cron** (decided 2026-11-08):
  no new service, account or database extension, it runs the same in prod,
  local dev and the SQLite test suite, and it's the same code the Avansa
  assistant already runs in production.

### Tracing — LangSmith, shipped 2026-09-27
Three environment variables (`LANGCHAIN_TRACING_V2`, `LANGCHAIN_API_KEY`,
`LANGCHAIN_PROJECT`) turn on tracing — near-zero effort since we're already on
LangChain/LangGraph and `langsmith` ships transitively with `langchain-core`
(no new dependency). Both agent-runtime entry points in
`api/app/agents/graph.py` pass a `config={"run_name": ..., "metadata":
{"business_id", "conversation_id"}}` into `.ainvoke()` — `run_chat_turn`
(`run_name="chat_turn"`) and `run_vapi_tool_call` (`run_name="vapi_tool:
<tool_name>"`) — so traces are filterable by tenant/conversation instead of
one flat list. Covered by
`api/tests/agents/test_langsmith_trace_metadata.py`.

- **Caveat, unchanged:** voice runs the model *inside Vapi*, so LangSmith traces
  the **web-chat** agent runs and the Vapi tool-call webhooks — not the spoken
  reasoning (that stays in Vapi's own dashboards).
- **`.env` alone was not enough — fixed 2026-09-27.** `Settings` reads `.env`
  via `pydantic-settings`, which only populates *declared* fields; `LANGCHAIN_*`
  aren't fields on `Settings`, so `extra="ignore"` silently dropped them —
  they never reached `os.environ`, which is where the `langsmith` SDK actually
  reads via `os.getenv`. `app/core/config.py` now calls `load_dotenv()` before
  `Settings` is built, so `.env` really does populate the process environment.
  No-op in prod (no `.env` file there; Railway's real env vars are never
  overwritten, since `load_dotenv()` defaults to `override=False`).
- **Service Keys need the Plus plan; use Personal Access Tokens on Free.**
  Service Keys (the type meant for backend/CI use, tied to a "service
  principal" rather than a human login) returned `403 Forbidden` on every
  call — trace ingestion, reads, even deleting the key itself errored with
  "Internal server error." Root cause: `Settings → Members` is entirely
  gated behind the Plus plan ($39/seat/mo), and the Free/Developer plan caps
  at **1 seat** — the one you're logged in as. A service principal needs a
  seat to hold a real role; with none available, the key material gets
  created but the principal it's tied to is never actually provisioned, so
  every authorized call 403s (and the half-provisioned state is also why
  deleting it errors). Personal Access Tokens don't need a second seat, so
  they work fine on Free and are what we use. (The two broken Service Keys
  were deleted 2026-10-22 without the error.)
  Tradeoff worth knowing: a PAT is tied to the creating user's login, not a
  service principal — revisit only if that becomes a problem, or if a future
  Plus upgrade (for Engine/Insights/unlimited seats) makes Service Keys
  worth switching to. **When a second developer joins** (which needs Plus
  anyway, since Free has one seat), switch the CI key to a Service Key and
  give the new developer their own PAT for local dev.
- **Which key lives where (rotated 2026-10-22).** All are PATs in
  Workspace 1, set to never expire, with a copy in Apple Passwords:
  - `avansa-frontoffice-dev (local api/.env)` → `LANGCHAIN_API_KEY` in
    `api/.env`, project `avansa-dev`.
  - `avansa-frontoffice-ci (GitHub evals workflow)` → GitHub secret
    `LANGCHAIN_API_KEY`, used by `.github/workflows/evals.yml` (project
    `avansa-evals-ci`).
  - `test key 1` → **not Avansa**: the `ecommerce-ai-assistant` project's
    local `backend/.env`. Don't delete it when cleaning up Avansa keys.
- **Prod tracing is off on purpose (decided 2026-10-22).** Railway has no
  `LANGCHAIN_*` vars. Turning it on would send real customers' chat
  messages and tool calls to LangSmith, and the privacy policy doesn't
  allow that yet:
  - §4 lists every service provider we share data with, and LangSmith
    isn't one of them.
  - §5 says Google Calendar data isn't shared outside Avansa. In calendar
    mode, tool outputs (open slots worked out from the owner's Google
    Calendar) would land in traces.
  - `privacy.html` is on Google's verified sign-in screen and Twilio's
    toll-free verification, so it's on the "must not change" list in
    `tasks/home-page.md` and needs David's sign-off.

  Retention, if we turn it on: LangSmith deletes a trace after 14 days,
  or 180 days if an online evaluator or automation rule touches it. That
  is shorter than our own transcript retention (privacy §7: life of the
  account), so nothing conflicts. The steps and draft policy wording are
  BACKLOG Group A #9; how to read dev traces is OPERATIONS §4.
- **If data-ownership or cost ever matter more than convenience → Langfuse**
  (open-source, self-hostable) is the fallback; our tools are plain functions, so
  switching later is cheap.

### Testing & evaluation — the stance
Tests (is our code correct? deterministic, free, every commit) are kept
separate from evals (how well does the model behave? statistical, billable,
run on demand). Four tiers: unit/API tests; **scripted golden tests** (a fake model
drives the real agent graph, tools and DB, so the outcome checks themselves
are proven in CI); **component evals** (real model, one pinned decision, N
runs); and **end-to-end evals** (a simulated customer against the real agent,
deterministic outcome checks on DB rows and `tool_logs`, plus a cross-family
LLM judge, gated on pass rates). Results are LangSmith experiments. Still
missing: judge calibration against human labels, voice-path evals, and live
outcome metrics from `tool_logs`. The whole picture — tiers, golden set,
judge, how to run, how to read results — is in [EVALS.md](EVALS.md).

## 12. Cost estimates (per active business, monthly)

| Item | Cost |
|---|---|
| Vapi calls (~50/mo, 3 min each) | $15–30 |
| Twilio SMS (~200/mo) | $2 |
| LLM API (chat + intake) | $5–10 |
| Embeddings + pgvector | ~$0.50 |
| Hosting share (Railway + Vercel + Supabase) | ~$5 |
| **Total cost per business** | **~$30–50** |
| **Price at Starter tier** | **$199** |
| **Margin** | **~75%** |

## 13. What we are explicitly NOT building in V1 (architectural restraint)

- Generic agent-builder UI or drag-drop workflow designer
- Multi-tenant admin console beyond the current platform-admin tools
- Real-time collaboration features
- CRM-style custom field engine
- Marketing automation (campaigns, drip sequences beyond simple follow-ups)
- Website builder
- Payment processing
- Per-user permissions on the knowledge base

We are a focused front office — not a generic agent platform (yet), not a CRM
replacement, and not a website builder. When in doubt, PRD §18 (non-goals) and
§11 (trust/fallback) keep scope honest.
