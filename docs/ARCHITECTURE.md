# Avansa Architecture

**Companion to PRD.md.** Date: 2026-05-10.

---

## 1. Stack

| Layer | Choice | Rationale |
|---|---|---|
| Frontend | Next.js 14 (App Router) + Tailwind + shadcn/ui | David has Next.js experience; ships fast; deploys to Vercel |
| Backend | Python 3.12 + FastAPI | David's strongest stack; great for AI orchestration |
| Database | Postgres (Supabase for dev, can move to AWS RDS later) | Standard; pgvector extension for RAG embeddings |
| ORM | SQLAlchemy 2.0 | Async, mature, David has experience |
| Queue | Inngest (preferred) or Trigger.dev | Durable jobs for follow-ups, sync retries, missed-call recovery; works with Vercel |
| Voice | Vapi (David has account) | Best abstraction over Twilio + LLM + TTS/STT for V1 |
| SMS | Twilio | Industry standard for SMS in US; Vapi has Twilio integration |
| LLM | Anthropic Claude (Sonnet for orchestration, Haiku for cheap tasks) + OpenAI fallback | Provider abstraction layer thin; swap models per task |
| RAG | pgvector + LangChain document loaders + custom retrieval | Avoids vendor lock; David has LangChain experience |
| Auth | Supabase Auth (dev) or Clerk (prod) | Owner/staff login only in V1; no complex multi-tenant in V1 |
| Hosting | Vercel for Next.js, Fly.io or Railway for FastAPI | Simple, cheap, deploys fast |
| Package manager | uv (Python) + pnpm (Node) | Fast; David has uv experience |
| Repo | Single repo `avansa` (monorepo): `web/`, `api/`, `agents/`, `shared/` | Easier solo dev; split later if needed |

## 2. System diagram (logical)

```
[Customer]
  ↓ (web chat, phone call, SMS)
[Channels Layer: Vapi / Twilio / Web widget]
  ↓
[Workflow Engine: Inngest jobs]
  ↓
[Agent Runtime: LangGraph orchestration over Claude + tools]
  ↓
[Business Objects: Postgres tables for Customer, Lead, Conversation, Booking, FollowUp]
  ↓
[Integration Adapters: Google Calendar (V1), Housecall Pro (V1.5), Boulevard (V2)]

[Knowledge: KnowledgeSource → chunked → pgvector → retrieved by Agent Runtime]
[Observability: ToolLog, ActivityLog, error dashboard]
```

## 3. Data model (Postgres tables)

| Table | Key fields |
|---|---|
| `businesses` | id, name, timezone, vertical, business_phone, plan, settings_json |
| `users` | id, business_id, email, role (owner/staff), auth_provider_id |
| `customers` | id, business_id, name, phone, email, address, preferences_json, external_ids_json |
| `conversations` | id, business_id, customer_id, lead_id, channel (chat/phone/sms), status, external_thread_id |
| `messages` | id, conversation_id, direction (in/out), sender_type (customer/ai/owner), body, timestamp, tool_calls_json |
| `leads` | id, business_id, customer_id, stage (`new\|qualified\|booked`), service_id, source, intake_json, score, created_at |
| `service_catalog_items` | id, business_id, name, duration_min, price_range_min, price_range_max, intake_schema_json, resources_required_json |
| `providers` | id, business_id, name, calendar_external_id, skills_json, home_base_address |
| `provider_availability` | id, provider_id, weekday, start_time, end_time, exceptions_json |
| `bookings` | id, business_id, lead_id, customer_id, service_id, provider_id, start_time, end_time, status (`scheduled\|completed\|cancelled\|no_show`), external_system, external_booking_id, sync_status, owner_approved_at |
| `followups` | id, business_id, lead_id, booking_id, trigger_type, channel, due_at, status, message_template_id |
| `agents` | id, business_id, type (concierge/qualification/booking/followup), instructions, use_knowledge, tone |
| `knowledge_sources` | id, business_id, source_type (pdf/url/text), name, status (indexed/pending/failed), source_uri |
| `knowledge_chunks` | id, source_id, content, embedding (vector), metadata_json |
| `tool_logs` | id, business_id, tool_name, input_json, output_json, error, created_at |

All tables have `business_id` FK and indexed for tenant isolation.

→ Full ER + field notes: [ARCHITECTURE_DETAILS.md — Data Model](ARCHITECTURE_DETAILS.md#data-model)

## 4. Booking integration adapter

One Python ABC interface, multiple implementations. 

**NativeCalendarAdapter (default):** availability and overlap-prevention enforced against `provider_availability` + `bookings` tables. No external dependency. Right for owner-operators who don't use a separate calendar app.

**GoogleCalendarAdapter (V1, opt-in):** creates a Google Calendar event when a booking is created; updates/deletes on reschedule/cancel. Opt-in via Settings → Appointment Booking (the "Book on a calendar" option).

**Adapter selection:** The factory (`api/app/adapters/booking/factory.py`) checks whether the business has an active `Integration` row with `provider = "google_calendar"`. If yes → `GoogleCalendarAdapter`. Otherwise → `NativeCalendarAdapter`. No per-business config in `settings_json` needed — the `Integration` table is the source of truth.

**`Integration` table**: stores per-business OAuth tokens and push-subscription metadata.
```
integrations: id, business_id (FK+idx), provider ("google_calendar"),
              access_token, refresh_token, token_expiry, calendar_id,
              push_config_json JSONB,  -- {channel_id, resource_id, expiry_ms, last_sync_at}
              created_at, updated_at
              UNIQUE(business_id, provider)
```

**Bidirectional sync — how it works:**

```
 AVANSA                                    GOOGLE CALENDAR
 ──────                                    ───────────────

 create_booking()  ──── events().insert() ──────────────► new event
 reschedule()      ──── events().patch()  ──────────────► updated event
 cancel()          ──── events().delete() ──────────────► event deleted
        (GoogleCalendarAdapter — api/app/adapters/booking/google_calendar.py)

                                 ┌──────────────────────────────────────────┐
 OAuth connect                   │ events().watch() subscription             │
 ──────────────────────────────► │ channel_id stored in push_config_json     │
                                 └──────────────────────────────────────────┘

 POST /integrations/google/       notification: "something changed"
 calendar-webhook  ◄─────────────────────────────────────── Google push
        │
        ├─ fetch events().list(updatedMin=last_sync_at, showDeleted=True)
        │
        ├─ match event["id"] → Booking.external_booking_id
        │
        ├─ event.status == "cancelled"  →  booking.status = "cancelled"
        ├─ event times changed          →  booking.start_time / end_time updated
        │                                  (direct DB write — no re-push to GCal)
        │
        └─ expiry < 2 days?  →  renew subscription (auto, no cron needed)
```

**Sync-loop prevention:** The webhook handler writes directly to the DB and never calls `GoogleCalendarAdapter`. If it did, the adapter would push the change back to GCal, which would fire another webhook, and so on indefinitely.

**Subscription lifecycle:** GCal subscriptions expire after ≤ 7 days. The webhook handler checks the expiry on every notification and renews automatically when less than 2 days remain. No external cron job required.

**WEBHOOK_URL requirement:** The GCal → Avansa direction requires `WEBHOOK_URL` to be a publicly reachable HTTPS URL (the same one used by Vapi). In local dev, run `ngrok http 8000` and set `WEBHOOK_URL=https://<your-id>.ngrok-free.app`. If `WEBHOOK_URL` is not set, the OAuth callback skips the subscription silently — Avansa → GCal still works.

**Transition behavior (Google Calendar connect/disconnect):**

*Connecting:* Forward-only. Existing `native` bookings are not back-synced. From the moment of OAuth completion, new bookings go to `GoogleCalendarAdapter` and a push-notification subscription is registered. The Settings UI makes this explicit. V1.5: add an optional one-time "Export upcoming bookings to Google Calendar" action post-connect (user-triggered, not automatic).

*Disconnecting:* The push-notification channel is stopped. Upcoming bookings are re-labeled (`external_system → "native"`, `sync_status → "synced"`, `external_booking_id → NULL`). Past bookings keep their original labels for audit history. Google Calendar events are **not deleted** — they remain in the owner's calendar but Avansa stops managing them.

V1.5: `HousecallProAdapter`. V2: `BoulevardAdapter`, `MindbodyAdapter`.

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

V1: `GoogleCalendarAdapter`. V1.5: `HousecallProAdapter`. V2: `BoulevardAdapter`, `MindbodyAdapter`.

→ Algorithm walkthrough + code: [ARCHITECTURE_DETAILS.md — Availability Algorithm](ARCHITECTURE_DETAILS.md#availability-algorithm)

## 5. Scheduling logic (V1)

Deterministic, no optimization. Inputs:
- Service duration
- Desired date range
- Provider's Google Calendar busy blocks (via Calendar API freebusy query)
- Gap padded around each booking — per-business, owner-set in Settings → Appointment Booking (`settings_json.appointment_gap_min`, default 0; field-service businesses set e.g. 20–30 min)
- Business hours from `businesses.settings_json`

A slot is bookable if: no calendar overlap, fits within business hours, respects the appointment gap from prior booking.

V1.5: real drive-time gaps via Google Maps Distance Matrix API.

## 6. Agent runtime (implemented 2026-05-12)

**Pattern: Concierge with LangGraph ReAct agent** (`langgraph.prebuilt.create_react_agent`).

One LangGraph agent handles the full conversation. Each turn:
1. Load prior `Message` rows from DB → convert to LangChain message format.
2. Render system prompt from `agents` table + `businesses` + `service_catalog_items` via Jinja2 template (`api/app/agents/config/templates/concierge.j2`).
3. Run `create_react_agent` with Claude Sonnet 4.6 and all tools — agent calls tools as needed, loops until `end_turn`.
4. Persist final AI reply to `messages` table.

No LangGraph checkpointer: state is reconstructed from DB messages each turn (V1 simplicity).

**Memory model.** The agent's memory *is* the Postgres conversation record — there's no separate memory store, Redis, or vector memory index. Working memory = the append-only `messages` rows; both chat and phone share the same tables. Within a conversation the agent always sees the **full** history (no window/truncation in V1 — every turn replays from the first message). Across conversations, durable facts are carried by the `customers` (matched by phone) and `leads` records (`intake_json` + a 2–4 sentence `conversation_summary`), not by replaying old transcripts. Mid-conversation scratch state (offered slots) lives in `conversations.state_json`. **Chat** persists each turn immediately; **phone (Vapi)** holds the live transcript in Vapi's runtime and writes it all to `messages` at `end-of-call-report`. Note the web widget keeps its `conversation_id` in **browser memory only** (React state — no `localStorage`/cookie), so a page reload, a new tab/window, or a reboot starts a fresh conversation even though the old `messages` still exist server-side. Full deep-dive (where stored, critical code lines, how far back, retention): [ARCHITECTURE_DETAILS.md — Conversation State & Agent Memory](ARCHITECTURE_DETAILS.md#conversation-state).

**Tools** (`api/app/agents/tools/`):
- `search_knowledge(query)` — pgvector cosine search on `knowledge_chunks`, falls back gracefully if no embeddings
- `create_lead(customer_name, phone, service_type, urgency, address, preferred_time?)` — creates `Customer` + `Lead`, links to conversation. When `preferred_time` is set (`preferred_time` / `booking_link` modes), the lead is also flagged with `requires_booking_followup=true` for dashboard surfacing.
- `update_lead_intake(lead_id, intake_details, conversation_summary?)` — merges additional intake fields and a summary into the existing lead
- `update_lead_change_request(request_type, note, preferred_time?, customer_name?, customer_phone?, service_type?)` — **non-calendar modes only.** Updates the conversation's existing lead with `change_request=true` or `cancellation_request=true`; creates a new tagged lead as fallback if no prior lead is linked.
- `send_booking_link(customer_phone?)` — **`booking_link` mode only.** Texts the owner's booking URL to the caller via `app.services.sms.send_sms`, logs the outbound `Message`, and records SMS consent.
- `get_availability(service_type, date_preference)` — **`calendar` mode only.** Calls the booking adapter, returns formatted slot list
- `create_booking(lead_id, provider_id, service_type, start_time)` — **`calendar` mode only.** Confirms booking via adapter, advances lead stage to "booked"
- `reschedule_booking(lead_id, new_start_time)` / `cancel_booking(lead_id, reason?)` — **`calendar` mode only.**
- `handoff_to_human(reason)` — logs escalation to `tool_logs`, returns standard message for agent to deliver

**Per-business tool filtering — `booking_mode`:** how the AI schedules is a single per-business mode in `settings_json.booking_mode` — one of `none` | `preferred_time` | `booking_link` | `calendar` (single source of truth: `app.models.business_booking_mode()`, defaulting to `none`; `business_booking_enabled()` and `business_booking_link_url()` are derived accessors). `get_tools(mode)` returns the right toolset, `run_chat_turn()` reads the mode and filters accordingly, and the same mode drives the Vapi assistant tool list and the conditional branches in `concierge.j2` (intake step 5, tool descriptions, style rules). `run_vapi_tool_call()` also refuses booking tools on the server side as defense in depth against a stale Vapi assistant config. (The earlier `booking_enabled` / `sms_booking_link_enabled` booleans were collapsed into `booking_mode` via an Alembic backfill migration.)

Every tool call writes to `tool_logs` via `write_tool_log()`.

**DB and business_id injection**: Tools are module-level (required by LangGraph's `@tool`). `ContextVar` objects (`db_session`, `current_business_id`, `current_conversation_id`) are set in `run_chat_turn()` before agent invocation and reset in a `finally` block. Coroutine-safe.

**Agent config → Vapi**: `AgentConfigService` (`api/app/agents/config/agent_config_service.py`) renders both the LangGraph system prompt and the Vapi assistant JSON from the same DB config. `POST /api/v1/agents/deploy` pushes to Vapi Management API on explicit owner action (not on every config save). The returned `vapi_assistant_id` is stored in `business.settings_json` for future PATCH deploys.

**Entry points**:
- Chat widget → `run_chat_turn()` in `api/app/agents/graph.py`
- Vapi tool calls → `run_vapi_tool_call()` in `api/app/agents/graph.py`, dispatched from `POST /api/v1/vapi/webhook`

**Multi-agent story**: Four independently-configurable agent types in the `agents` table (concierge, qualification, booking, followup). The concierge config is active for all live conversations. Other types are loaded by their respective nodes in future iterations (V1.5+) or background Inngest jobs (followup agent).

→ Deep-dive: [ARCHITECTURE_DETAILS.md — Agent Runtime](ARCHITECTURE_DETAILS.md#agent-runtime)

## 7. RAG and knowledge

**Status: Implemented (May 2026)**

### Ingestion pipeline

`api/app/services/knowledge_ingestion.py`

1. Owner adds a source (URL, text paste, or PDF) via Settings → Knowledge tab or `POST /api/v1/knowledge`
2. Source is saved with `status="pending"` and ingestion runs as a FastAPI `BackgroundTask`
3. Text extraction:
   - `url` → `httpx.get` → `html2text` → plain text
   - `text` → content stored in `source_uri` (Text column, no migration needed)
   - `pdf` → `pdfplumber` text extraction
4. Chunking: ~500 chars, 50-char overlap, breaks at paragraph/sentence/word boundaries
5. Embedding: OpenAI `text-embedding-3-small` (1536 dims), stored in `knowledge_chunks.embedding` (pgvector Vector column)
6. Source `status` → `"indexed"` on success, `"failed"` on error

If `OPENAI_API_KEY` is not set (local dev), chunks are stored without embeddings — the search tool falls back gracefully.

### Retrieval

`api/app/agents/tools/search_knowledge.py`

- Embed query → cosine similarity search (`<=>` operator) on `knowledge_chunks`
- Filter by `business_id` via join on `knowledge_sources`
- Return top-5 chunks, injected into agent context

### API endpoints

`api/app/api/v1/knowledge.py`

- `GET /api/v1/knowledge` — list sources with chunk count
- `POST /api/v1/knowledge` — create source, triggers background ingestion
- `GET /api/v1/knowledge/{id}` — get status (used for polling in the UI)
- `DELETE /api/v1/knowledge/{id}` — delete source + all chunks (cascade)

### Settings UI

Settings → Knowledge tab (`web/app/app/settings/settings-tabs.tsx`)
- List view with type badge, status chip (indexed ✓ / pending ⏳ / failed ✗), chunk count
- Add URL or text; status chip updates live via 3s polling

### Information priority model

The agent draws facts from three tiers, in this order:

| Tier | Source | What lives here | Why it wins |
|---|---|---|---|
| **1 — System prompt (authoritative)** | DB tables rendered into `concierge.j2` at conversation start | Service names, price ranges, business hours, timezone, business description | Always in context; rendered fresh from DB on every turn; owner-managed via Settings UI |
| **2 — Knowledge base (supplementary)** | `knowledge_chunks` fetched via `search_knowledge` tool call | Detailed FAQs, project case studies, service-area detail, policies, equipment guides | Called on-demand when question needs depth the system prompt doesn't cover |
| **3 — LLM general knowledge (never for business facts)** | Model weights | Nothing business-specific | Style rule forbids guessing: agent says "I'll check with the team and follow up" |

**How the agent knows to respect this order:**

- **System prompt data always wins by position.** The system prompt is injected before any user messages. The LLM sees services, hours, and pricing as ground truth before the conversation begins. When the knowledge base returns a conflicting price, the system-prompt value dominates by context position.
- **Style rule reinforces it.** `concierge.j2` includes: *"When a customer asks about service areas, locations, specific projects, pricing specifics, or any factual business detail, always call search_knowledge first — even if the system prompt has some information. The knowledge base has the authoritative and complete answer."* This pushes the agent to search for depth without overriding structured data.
- **Tool description scopes the knowledge base correctly.** `search_knowledge` is described as handling projects, case studies, FAQs, and location detail — not as a source for price ranges or hours. The LLM infers the knowledge base supplements rather than replaces structured config.

**Known limitation — no hard enforcement.** If a knowledge base document contains pricing that contradicts the service catalog, there is no code-level enforcement that picks the system prompt value. The LLM resolves the conflict by heuristic (system prompt data usually wins by position). To avoid confusion: keep pricing and hours exclusively in Settings → Services and Settings → Hours; use the knowledge base only for content that has no structured equivalent.

### Rules

- **Critical:** structured business data (hours, availability, provider skills, durations) does NOT come from RAG. It comes from DB tables. RAG is for FAQs, pricing guides, policies, service descriptions, and case studies.
- Low retrieval confidence → agent asks clarifying question rather than guessing.
- One shared knowledge base per business; chunk_count displayed in Settings.

## 8. Voice and telephony (Vapi)

V1 modes:

| Mode | Trigger | Implementation |
|---|---|---|
| AI-first | Always answer with Vapi | Phone rings → Vapi answers → conducts call → calls Avansa webhook for tool calls |
| Human-first with fallback | Ring owner N seconds, then Vapi | Twilio dial-flow rings owner; on no-answer transfers to Vapi |
| Missed-call recovery | Owner declined or didn't pick up | Vapi/Twilio webhook fires "missed call" event → Avansa queues SMS recovery job |
| Human takeover mid-call | Conversation flag set | Vapi transfers call to owner; conversation thread continues |

V1 phone number: Vapi-provisioned via `POST /api/v1/agents/provision-phone` (uses `numberDesiredAreaCode` param if owner specifies one). Number is stored as E.164 (`+14255551234`) in `business.settings_json.vapi_phone_number`; UI formats to `(425) 555-1234` for display only. V1.5: port owner's existing business number.

→ Webhook flow + sequence diagrams: [ARCHITECTURE_DETAILS.md — Vapi Webhook Flow](ARCHITECTURE_DETAILS.md#vapi-webhook-flow)

## 9. API surface (FastAPI)

| Group | Endpoints |
|---|---|
| Auth | `POST /auth/login`, `GET /auth/me` |
| Business | `GET /business`, `PATCH /business`, `GET /business/settings` |
| Inbox | `GET /conversations`, `GET /conversations/{id}`, `POST /conversations/{id}/messages` |
| Leads | `GET /leads`, `POST /leads`, `PATCH /leads/{id}` |
| Bookings | `GET /bookings`, `POST /bookings`, `GET /bookings/{id}`, `PATCH /bookings/{id}`, `POST /bookings/{id}/cancel`, `POST /bookings/{id}/reschedule` |
| Followups | `GET /followups`, `POST /followups/{id}/send`, `PATCH /followups/{id}` |
| Knowledge | `POST /knowledge-sources`, `GET /knowledge-sources`, `POST /knowledge-sources/{id}/reindex` |
| Integrations | `POST /integrations/google-calendar/connect`, `POST /webhooks/{provider}` |
| Voice | `POST /api/v1/vapi/webhook` — single handler dispatches on Vapi message type. Branches today: `assistant-request`, `tool-calls`, `end-of-call-report`, `status-update`. `hang` is subscribed in `serverMessages` but currently falls through to a no-op 200; `speech-update` is `clientMessages`-only and never reaches the server. Auth via shared secret (`Authorization: Bearer` or `X-Vapi-Secret`) or HMAC (`X-Vapi-Signature: sha256=…`); see `docs/vapi-setup.md` → Webhook authentication. |
| Agent | `POST /agents/{id}/chat` (web chat widget endpoint) |

## 10. Engineering milestones (May 10 → May 17)

| Day | Milestone | Exit criteria |
|---|---|---|
| Sun May 10 | Repo + landing on production | `avansa.ai` live on Vercel from GitHub repo; Tally form integrated |
| Mon May 11 | Vapi voice demo on landing page | Click-to-call demos for 3 verticals (HVAC, med spa, law office) working from `avansa.ai` |
| Tue May 12 | Backend skeleton + DB | FastAPI bootstrapped, Postgres schema migrated, seed data; auth working |
| Wed May 13 | Chat widget + agent runtime | Embeddable chat widget, agent answers from RAG, creates leads |
| Thu May 14 | Booking flow + Google Calendar | Lead → availability check → booking → Google Calendar sync |
| Fri May 15 | Missed-call recovery + Vapi inbound | Real phone number, missed call → SMS, SMS conversation books appointment |
| Sat May 16 | Owner dashboard + polish | All 7 IA tabs functional, owner can review/edit/cancel |
| Sun May 17 | a16z application + demo recording | Updated app submitted, 5-minute Loom of full flow, customer conversation notes |

## 11. Security and privacy

- Tenant isolation by `business_id` on every table and every query (enforce via row-level policies in Supabase or middleware in FastAPI)
- Encrypted secrets for integrations (Vapi key, Twilio key, Google OAuth tokens) — use Vercel env vars + Supabase secrets
- Log every tool call and every external mutation
- Don't store raw call audio long-term; transcripts only after 7 days
- No HIPAA scope in V1 — refuse to onboard healthcare verticals until compliance mode is built
- For legal verticals (V2): add conflict-check fields and disclaimers
- Observability. Agent runs are traced to LangSmith (LANGCHAIN_PROJECT=avansa-{env}). Every tool call also writes to tool_logs as a durable audit trail. Platform admins (Avansa staff) can view any business's data through the admin business-switcher; all admin views are logged with actor_type=platform_admin for accountability.

## 12. Cost estimates (per active business, monthly)

| Item | Cost |
|---|---|
| Vapi calls (50 calls/mo avg, 3 min each) | $15–30 |
| Twilio SMS (200 messages/mo) | $2 |
| Claude API (orchestration + intake) | $5–10 |
| Embedding + pgvector | $0.50 |
| Hosting share (Vercel + Fly.io + Postgres) | $5 |
| **Total cost per business** | **~$30–50** |
| **Price at Starter tier** | **$199** |
| **Margin** | **~75%** |

## 13. What we are explicitly NOT building in V1 (architectural restraint)

- Generic agent builder UI
- Workflow designer with drag-drop
- Multi-tenant admin console
- Real-time collaboration features
- Custom field engine (CRM-style)
- Marketing automation (campaigns, drip sequences beyond simple follow-ups)
- Website builder
- Payment processing
- Per-user permissions on knowledge base
