# Avansa Operations

**How to run, observe, and debug Avansa** — in local development and in
production. Companion to [ARCHITECTURE.md](ARCHITECTURE.md) (the system) and
[ARCHITECTURE_DETAILS.md](ARCHITECTURE_DETAILS.md) (the internals).

Production stack: **Supabase** (Postgres + Auth) · **Railway** (API) · **Vercel**
(dashboard + landing). Full deploy steps live in
[PRODUCTION_SETUP.md](PRODUCTION_SETUP.md).

---

## 1. Where the logs are

Logging is set up in [`api/app/main.py`](../api/app/main.py): structured logs
(structlog) flow to standard output always, and to a rotating file only if
`LOG_TO_FILE=true`. The **renderer switches on `ENV`** — colored, human-readable
lines in dev; single-line JSON in production (so Railway/log tools can parse it).

### Local development

You run each piece in its own terminal tab (see [README.md](../README.md) →
"Daily dev loop"):

| Tab | Command | Logs you get |
|---|---|---|
| **API** | `cd api && make dev` | Backend logs on **stdout**, colored: uvicorn request lines, our structured events (e.g. `agent.update_lead_change_request.updated`, `gcal.webhook.received`), and SQLAlchemy warnings. This is the main place to watch the agent work. |
| **Dashboard** | `cd web/app && pnpm dev` | Next.js server logs (server components, route handlers, build/type errors) on stdout. **Client-component** logs (the chat widget, browser errors) show in the **browser DevTools console**, not this tab. |
| **Webhook tunnel** *(optional)* | `ngrok http 8000` | Request lines for anything external (Vapi, Twilio, Google) hitting your local API. Copy its `https://…ngrok…` URL into `WEBHOOK_URL` and the provider's config. |

To dig into what the *agent* did (tools, inputs, outputs), the durable record is
the `tool_logs` table (§3), not the console.

**Optional file logs.** Set `LOG_TO_FILE=true` to also write JSON logs to
`api/logs/avansa.log`, rotated at midnight and kept `LOG_RETENTION_DAYS` days
(default 30). Off by default; handy if you want to grep a past run.

Useful dev commands (from `api/`, via `uv`, or after
`source api/.venv/bin/activate`):
```bash
make dev            # API with autoreload
make test           # pytest
make migrate        # alembic upgrade head
make seed           # insert the sample business
uv run python scripts/onboard_business.py --all   # every business spec in scripts/businesses/ (prod-safe; see §8)
psql avansa         # open the dev DB directly (for the SQL in §3/§4)
```

### Production

| Component | Where to read logs |
|---|---|
| **API (Railway)** | Railway → your API service → **Deployments → View Logs**. JSON on stdout; `LOG_TO_FILE=false` because Railway containers are ephemeral (a file would vanish on redeploy). Railway keeps a rolling window of recent logs. |
| **Dashboard (Vercel)** | Vercel → project → **Deployments → Runtime Logs** (and Functions logs) for server-side Next.js; client errors are in the visitor's browser. |
| **Database (Supabase)** | Supabase dashboard → **Logs** (Postgres) for DB-level issues; the **SQL editor** to run the queries in §3/§4 against prod data. |
| **Voice (Vapi)** | Vapi's own dashboard has per-call logs and transcripts — the only place to see a *live* call, since our DB gets the transcript only at end-of-call. |

Quick health check after a deploy: `curl https://<api-domain>/healthz` → `200`.
A `500` almost always means a bad env var — check Railway's deploy logs.

---

## 2. The audit trail: `tool_logs`

Every tool the agent calls writes a row via
[`write_tool_log`, `tool_logger.py:17`](../api/app/agents/tools/tool_logger.py#L17):
`tool_name`, `input_json`, `output_json`, `error`, `business_id`, `created_at`.
Some admin actions log here too (e.g. `admin_business_switch`). It's **append-only**
— the durable "what did the AI actually do" record.

There is **no viewer UI or API yet** — today you read it with SQL (§3). Building a
viewer is small and high-value; it's near the top of [BACKLOG.md](BACKLOG.md).

---

## 3. Debugging a bad conversation (runbook)

When "the AI did something wrong," work from the transcript to the tools:

```
1. Find the conversation
   - Dashboard: Inbox → open the conversation.
   - SQL:  SELECT id, channel, status, created_at
             FROM conversations
            WHERE business_id = '<biz>' ORDER BY created_at DESC LIMIT 20;

2. Read the transcript (what was actually said)
   SELECT direction, sender_type, body, created_at
     FROM messages WHERE conversation_id = '<conv>' ORDER BY created_at;
   ⚠ Voice calls have ZERO messages until the call ends — during a live call the
     transcript is inside Vapi (check the Vapi dashboard).

3. Read the exact prompt the model saw
   SELECT system_prompt FROM conversations WHERE id = '<conv>';
   (This is the rendered concierge.j2 for that turn — tone, services, hours,
    booking-mode branches. Great for "why did it say/skip that?")

4. Read what tools ran, with inputs/outputs/errors
   SELECT tool_name, input_json, output_json, error, created_at
     FROM tool_logs
    WHERE business_id = '<biz>'
      AND created_at BETWEEN '<call start>' AND '<call end>'
    ORDER BY created_at;

5. Cross-check config if the behavior is "wrong mode"
   - settings_json.booking_mode  → is it none/preferred_time/booking_link/calendar?
   - agents.voice_agent_enabled  → is the phone agent even on?
```

In local dev, LangSmith (§4) also gives you a visual step-by-step trace of
the reasoning between tool calls. It's off in prod, and it deletes traces after
about 14 days anyway, so `tool_logs` remains the durable record.

---

## 4. Tracing and evaluation

### Tracing — LangSmith: what it records and where to look
Why we picked LangSmith and how it's wired is in
[ARCHITECTURE.md §11](ARCHITECTURE.md). This is the how-to.

**What a trace is.** One web-chat turn (`chat_turn`) or one phone-call tool
call (`vapi_tool:<tool name>`): the prompt, each model call, each tool call
with its inputs and output, timings and token counts. Every trace carries
`business_id` and `conversation_id` in its metadata. On a phone call, only
the tool calls are traced; the spoken back-and-forth runs inside Vapi, so
look at Vapi's call logs for that.

**Where tracing is on (as of 2026-10-22):**

| Where | Traced? | LangSmith project |
|---|---|---|
| Local dev (`api/.env`) | Yes | `avansa-dev` |
| GitHub evals workflow | Yes | Experiments under **Datasets & Experiments** (see [EVALS.md §7](EVALS.md)) |
| Prod (`api.avansa.ai`: real calls and chats) | **No, on purpose** | none |

Prod stays off until LangSmith is added to the privacy policy. The steps to
turn it on, including draft policy wording, are BACKLOG Group A #9. Until
then, debug a real call or chat with the dashboard's Inbox, the
`tool_logs` SQL in §3, and Vapi's **Call Logs**.

**See a dev trace:**
1. Start the API (`cd api && make dev`) and the dashboard
   (`cd web/app && pnpm dev`).
2. Chat with the seed business (Mike's HVAC) at
   `http://localhost:3000/widget?businessId=22222222-2222-2222-2222-222222222222`.
3. Open [smith.langchain.com](https://smith.langchain.com) (sign in as
   David; Workspace 1) → **Tracing** (older screens say **Tracing
   Projects**) → `avansa-dev`. The newest `chat_turn` rows are your chat;
   click one to see each step.
4. To narrow it down, add a filter on **Metadata**: `conversation_id` =
   the id from the dashboard Inbox URL, or `business_id` for one tenant.

**Past data.** LangSmith keeps a trace for **14 days** by default ("base"
retention). A trace that an online evaluator or automation rule touches is
upgraded to **180 days** ("extended"); new evaluators and rules do this
unless you turn it off when you set one up. Deletion isn't exact to the
day: on 2026-10-22, `avansa-dev` still held `chat_turn` traces from
2026-10-02. So expect roughly the last two weeks, and copy anything you
need to keep (for example into a golden scenario, [EVALS.md](EVALS.md)).

**Turning it on somewhere new:** set `LANGCHAIN_TRACING_V2=true`,
`LANGCHAIN_API_KEY=<a LangSmith personal access token>` and
`LANGCHAIN_PROJECT=avansa-<env>`. Which key lives where is in
ARCHITECTURE §11.

**Alternatives** if data ownership or cost matter more than convenience:
**Langfuse** (open-source, self-hostable) is the strongest fallback;
**Arize Phoenix** (OSS, local-first) is good for RAG/eval; **Helicone** is
the lowest-effort proxy option.

### Manual test calls: use fake 555-01xx phone numbers

When you test the AI by phone or chat and it asks for your number, **give a
number in the 555-0100 to 555-0199 range**, e.g. 425-555-0101, 206-555-0150.
In US/Canada numbering those are reserved for fiction and never belong to a
real person, so:
- they pass the AI's phone-number check (`app/agents/tools/phone.py`),
- no real stranger can ever get a text or callback from a test (booking links
  today, and reminders or text-backs later),
- it's easy to keep test personas apart: bump the last two digits for each one
  (Susan 0101, Tom 0102, …).

Avoid made-up numbers outside that range, and other people's real numbers:
prod Twilio is live and texts real phones. Reusing a number by mistake is
harmless. The same number with a different name becomes a separate customer
(matching needs phone *and* a compatible name), and the same name links to
the existing customer, like a real returning caller.

### Testing & evaluation — by layer

The full explanation — tests vs evals, the golden set, the judge, how to run
each tier, and how to read results in LangSmith — lives in
**[EVALS.md](EVALS.md)**. Status by layer:

| Layer | What it checks | Today | Where |
|---|---|---|---|
| **1. Tool logic** | Each tool's behavior in isolation, no LLM (availability math, overlap/gap, lead writes, SMS opt-out) | ✅ Exists | `api/tests/agents/test_booking_tools.py`, `test_lead_tools.py`, `test_native_adapter.py`, `test_send_booking_link.py`, `test_summarize.py` |
| **2. Prompt rendering** | The rendered `concierge.j2` contains/omits the right instructions per booking mode/tone | ✅ Exists | `api/tests/agents/test_agent_config_service.py`, `test_handoff_instructions.py` |
| **3. Runtime plumbing** | `run_chat_turn` wiring, ContextVars, the availability pre-fetch, the chat endpoint (agent stubbed) | ✅ Exists; a conftest guard fails any unit test that reaches a real LLM | `api/tests/agents/test_graph_availability_refinement.py`, `api/tests/test_api_chat.py`, `api/tests/conftest.py` |
| **4. Golden conversations** | Scenarios (persona + goal + facts + expected outcome) run through the real agent; deterministic outcome checks on DB rows and `tool_logs` | ✅ Exists — scripted-model tier in CI; live component + end-to-end tiers on demand | `api/evals/scenarios/`, `api/tests/golden/`, `make eval-component`, `make eval-e2e` |
| **5. Response quality (LLM-as-judge)** | Task success, groundedness, booking-mode compliance, tone, conciseness, scored 1–5 by an Anthropic judge; tracked as LangSmith experiments | ✅ Exists — sanity-checked, **not yet calibrated against human labels** | `api/evals/judge.py`, `api/tests/golden/test_judge_sanity_live.py` |
| **6. Outcome metrics** | Booking-completion rate, handoff rate, tool calls per conversation from production `tool_logs` | ❌ Missing | *planned* — latency per turn and tool calls per turn are available now via `api/scripts/latency_report.py` |

This is tracked in [BACKLOG.md](BACKLOG.md).

---

## 5. Data retention (what's kept, and for how long)

There is **no automatic purge job** in V1 — the "delete transcripts after 7 days"
line in ARCHITECTURE.md §11 is a stated policy, not implemented behavior.

| Data | Store | Dev | Production |
|---|---|---|---|
| Conversation transcripts (`messages`) | Postgres | Kept **indefinitely** | Kept **indefinitely** |
| Tool audit log (`tool_logs`) | Postgres | Indefinitely (append-only) | Indefinitely |
| Raw call audio | — | **Never stored** (Vapi text transcript only) | Never stored |
| App/server logs | stdout | Terminal only, not persisted | Railway captures stdout; Railway's rolling retention |
| Optional log file | `api/logs/avansa.log` | Only if `LOG_TO_FILE=true`; rotated daily, kept `LOG_RETENTION_DAYS`=30 | **Off** (`LOG_TO_FILE=false`) |

Note `LOG_RETENTION_DAYS` governs only the optional log *file*, and is unrelated to
the (unbuilt) 7-day transcript policy. Implementing the transcript purge is a V1.5
backlog item.

---

## 6. Common issues

The ones actually worth keeping in your head (symptom → cause → fix):

| Symptom | Likely cause | Where to look / fix |
|---|---|---|
| **Vapi calls fail; `Invalid signature` 401s** on `/vapi/webhook` | `VAPI_WEBHOOK_SECRET` on Railway ≠ the secret bound to the Vapi assistant/org | Railway → Variables; re-sync per [PRODUCTION_SETUP.md](PRODUCTION_SETUP.md) → webhook auth. In dev, verification is skipped. |
| **API won't start / DB connection errors on Railway** | Using the IPv6 direct Supabase host (Railway can't reach it) | Use the Supabase **Session pooler** URI (`…pooler.supabase.com:5432`, user `postgres.<ref>`). |
| **500s or "relation does not exist" in prod** | Migrations not applied to the prod DB | Should be rare as of 2026-09-27 — Railway's **Settings → Deploy → Pre-deploy Command** runs `alembic upgrade head` on every deploy automatically (a dashboard setting, not a config file — see PRODUCTION_SETUP.md §1c for why). First check the deploy's logs for that step actually running; if it's missing or failed, fall back to `cd api && make migrate-prod` (reads `api/.env.prod`; the Makefile lives in `api/`, so running it from the repo root fails with "No rule to make target"). |
| **AI won't ask a time or book anything** | `booking_mode` is `none` (the default for a new business — pure message-taker) | Settings → Appointment Booking; pick `booking_link` or `calendar`. |
| **AI says a day is full, or won't offer a requested time of day** | Either the agent dropped the customer's constraint before calling the tool, or the calendar really is booked | See "Availability answers that look wrong" below — one log line tells you which. |
| **Phone agent "paused," no tools** | `agents.voice_agent_enabled = false` | Settings → Concierge Agent → enable; it redeploys to Vapi. |
| **Knowledge search gives generic answers (dev)** | No `OPENAI_API_KEY`, so chunks were stored without embeddings and search degrades | Set the key and re-index the source; not an error, just degraded search. |
| **Google-calendar changes stop syncing into Avansa** | The watch couldn't be renewed (look for `gcal.watch_renewal.failed` in the logs: usually revoked Google access), the renewal job isn't running (no `gcal_watch_renewal` row in `scheduled_tasks`, or `SCHEDULER_ENABLED=false`), or `WEBHOOK_URL` isn't a public HTTPS URL | Reconnect Google (or `POST /integrations/google/subscribe`); ensure `WEBHOOK_URL` is set (ngrok in dev). A restart books the renewal job again if it's missing. Outbound Avansa→Google still works meanwhile. |
| **Vapi/Twilio can't reach local dev** | No public tunnel to `localhost:8000` | Run `ngrok http 8000` and set `WEBHOOK_URL` to its HTTPS URL + the provider's webhook config. |
| **CORS errors from the dashboard in prod** | `CORS_ORIGINS` still points at localhost | Set it to the real dashboard origin (Railway Variables). |
| **`make dev` can't connect to Postgres (dev)** | Postgres not running, or a second Postgres install shadowing it on `PATH` | `brew services start postgresql@18`; remove any other Postgres (Postgres.app, etc.) to avoid PATH conflicts (README). |

### Supabase public API lock-down

Supabase serves every table in `public` over its Data API to anyone with
the publishable key, which the dashboard has to ship to the browser for
sign-in. Avansa never reads tables that way (the API connects to Postgres
directly as `postgres`), so migration `07156adef03f` turns on row-level
security for every table and revokes all access from the `anon` and
`authenticated` roles, including on tables later migrations create.

To verify prod (read-only), connect with the prod `DATABASE_URL` and run:

```sql
SELECT c.relname,
       c.relrowsecurity                                AS rls_on,
       has_table_privilege('anon', c.oid, 'SELECT')    AS anon_can_read
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' AND c.relkind = 'r'
ORDER BY 1;
```

Every row should show `rls_on = t` and `anon_can_read = f`. A new table
showing `rls_on = f` means its migration ran before this one's default
privileges applied or was created by another role: re-run the lock-down
(`ALTER TABLE public.<name> ENABLE ROW LEVEL SECURITY`) in a new migration.

### Availability answers that look wrong

When a customer is told a day is full, or a "do you have anything in the
afternoon?" gets brushed off, the question to settle first is **whether the tool
was even asked the right thing**. These structlog events answer it:

| Event | What it tells you |
|---|---|
| `get_availability.date_resolved` | The `date_preference` the agent **actually passed**, and the date range it resolved to |
| `availability.request` | `limit`, `local_start_hour` / `local_end_hour`, business tz, service duration |
| `availability.result` | `slots_found`, `slots_skipped_past`, `slots_skipped_overlap`, first/last slot |
| `availability.existing_bookings` | What blocked slots, in local time |
| `tool_log.write_failed`, `get_availability.error`, `run_chat_turn.error` | Failures the customer never sees — always worth grepping |

**The triage rule:** if the customer's words ("afternoon", "after 3") are missing
from `date_resolved.date_preference`, it's an agent/state bug. If they're there
and `availability.result` reports `slots_found=0`, it's a calendar/data question
— check provider windows and bookings.

Straight from the DB, no Railway access needed (`api/.env.prod` → `DATABASE_URL`,
drop the `+asyncpg`):

```sql
-- what the tools were asked and answered (tool_logs has no conversation_id yet,
-- so bound it by the conversation's time window)
select created_at, tool_name, input_json, output_json, error from tool_logs
where business_id = :biz and created_at between :start and :end order by created_at;

-- did the agent even know about the slots it had already offered?
select state_json ? 'last_offered_slots'                        as has_slots,
       system_prompt ilike '%current conversation state%'        as has_state_block
from conversations where id = :conversation_id;

-- ground truth: was the day actually open?
select p.name, pa.weekday, pa.start_time, pa.end_time
from providers p join provider_availability pa on pa.provider_id = p.id
where p.business_id = :biz;
```

`has_state_block = false` on a turn where slots had already been offered means
the conversation-state write was lost, so every "call get_availability again"
instruction was missing from that turn's prompt. `output_json.slots_offered_total`
on the `get_availability` row is the count of times that were genuinely open —
compare it against what the customer was told.

---

## 7. Operational gaps (tracked in BACKLOG)

Known things that aren't built yet, so nobody mistakes them for working:

- **Tool-log viewer** — no UI/API; SQL only.
- **LangSmith tracing in prod** — on in dev and CI evals, off in prod until the
  privacy policy lists LangSmith (BACKLOG Group A #9).
- **7-day transcript purge** — policy only; transcripts kept indefinitely.
- **Follow-up sending** — the `followups` table + review API exist, but nothing
  generates or sends them.
- **Google Calendar subscription auto-renew** — renewal piggy-backs on incoming
  pings; a proactive job is needed so inbound sync can't silently lapse.

---

## 8. Onboarding a business

[`api/scripts/onboard_business.py`](../api/scripts/onboard_business.py) stands up
a business from **one TOML spec file** in
[`api/scripts/businesses/`](../api/scripts/businesses/). The spec holds what an
owner would otherwise type into Settings: hours, booking mode (and booking
link), service catalog with durations and prices, bookable providers, a curated
fact sheet, and the exact website pages to index into the knowledge base. Two
specs to copy from:

- `clubhouse_golf.toml`: `booking_link` mode, no providers (bays booked on Trackman).
- `pnw_golf.toml`: `calendar` mode with two bookable instructors.

The script is **prod-safe**: it touches only the businesses in the specs you
pass, and it's idempotent. A re-run converges the rows and skips pages already
indexed.

### Steps

All commands run from `api/`.

1. **Find the business's own pages.** This touches no database. Links to other
   domains (Instagram, booking vendors, etc.) are dropped:
   ```bash
   uv run python scripts/onboard_business.py --discover https://theclubhousegolfstudiowa.com/
   ```
   It prints a ready-to-paste `[website]` block and a fresh `business_id`.
   Drop pages that aren't worth indexing (legal boilerplate, blog spam).
2. **Write `scripts/businesses/<slug>.toml`.** Copy the closest example spec. Rules:
   - `booking_mode` defaults to `calendar` (the native Avansa calendar, no
     Google connection), which needs at least one `[[providers]]`. Set it to
     `none`, `preferred_time` or `booking_link` (needs `booking_link_url`)
     to override.
   - In `calendar` mode a service is offered with any provider unless it
     lists `required_skills` (e.g. `["dry_eye"]`). Then only providers whose
     `skills` include all of them are offered or booked. Naming a
     practitioner in the service name does *not* steer the agent; required
     skills do. Spaces and underscores are the same (`"dry eye"` =
     `"dry_eye"`). Owners can also set these in Settings → Services &
     Pricing ("Who can do it") and edit staff skills under Appointment
     Booking. A re-run only overwrites a service's skills when the spec
     lists some, so owner choices survive.
   - Only list things a customer can actually *book* as `[[services]]`. Put
     "coming soon" programs, memberships and policies in the fact sheet. The
     agent treats the catalog as authoritative and will happily "sign people
     up" for anything listed there.
   - Prices: set `price_min` alone for "from $X", or leave both empty when the
     business doesn't publish one. Without a price, the agent answers price
     questions from the knowledge base (see the BACKLOG item on keeping prices
     in sync with the website).
   - When a price isn't the whole cost (a visit fee, a price per unit), say what
     it covers in `price_note`, e.g. `"diagnostic visit only; parts and labor
     quoted on site"`. Without it the agent gives the number as the full price,
     even if the fact sheet explains it.
   - Service, provider and owner ids may be omitted. They're derived from
     `business_id`, so they stay stable across runs and environments.
3. **Validate and run in dev**, then try it in chat (`/api/v1/chat/message`
   with the `business_id`):
   ```bash
   uv run pytest tests/test_onboard_business.py   # loads + validates every spec
   uv run python scripts/onboard_business.py --spec scripts/businesses/<slug>.toml
   ```
4. **Run against prod**, then give the business a phone line:
   ```bash
   set -a; . ./.env.prod; set +a
   uv run python scripts/onboard_business.py --spec scripts/businesses/<slug>.toml
   uv run python scripts/provision_phones.py --business-id <business_id> --area-code 425
   uv run python scripts/check_vapi_drift.py        # expect drifted=0
   ```
   `provision_phones.py` buys a local number in the Avansa Front Office
   Twilio subaccount (about $1.15/month) and imports it into Vapi, so
   `.env.prod` needs that subaccount's `TWILIO_ACCOUNT_SID` /
   `TWILIO_AUTH_TOKEN` as well as `VAPI_API_KEY`. Re-running never buys a
   second number. To take a line away later (the business keeps web chat),
   use **Release** in the admin page's "AI line" column.
   If a page fails to index (the Supabase pooler drops long connections),
   the script retries it once. If it still fails, the script exits 1 and
   names the page; re-run the same command to finish it.
5. **Optional demo page:** copy `web/landing/acewellness_demo.html`, set
   the AI phone number and `data-business-id`, and add a card to `web/landing/demo-sites.html` (the
   full list). Add it to the home page's `#demo-sites` section too only if it's
   a new industry; the home page shows one demo per industry.

### Arguments

| Argument | Meaning |
|---|---|
| `--spec PATH` | Spec to onboard. Repeat to onboard several. |
| `--all` | Onboard every `*.toml` in `scripts/businesses/`. |
| `--discover URL` | Print the site's same-domain pages for a new spec (no DB writes). |
| `--refresh-knowledge` | Delete and re-fetch the website pages of the businesses being onboarded (use after the business updates its site). |

Exactly one of `--spec`, `--all` or `--discover` is required.

### What re-running does (and doesn't) change

- **Converged from the spec:** name, phone, timezone, hours, booking mode,
  address, services (by id), providers and their availability, and the fact
  sheet. A changed fact sheet replaces the old one.
- **Never removed:** Vapi assistant and phone keys, a `booking_link_url` the
  owner saved in Settings, and services that exist in the DB but not in the
  spec. These are reported as `⚠ services in the DB but not in the spec`.
  Delete them by hand if they're really gone, after checking that no bookings
  point at them.
- **After changing a business that already has a phone line,** redeploy its
  assistant so the voice prompt picks up the change:
  `uv run python scripts/deploy_vapi_assistant.py --business-id <id>`.

## 9. Customer email setup (Contacts M5)

Customer email (the AI answering customers' emails, and campaigns in M6) is
off until these are set. Everything is in the Front Office's own Resend team
(the one `RESEND_API_KEY` belongs to), not the Avansa assistant's.

1. **Domain.** Resend > Domains > Add `mail.business.avansa.ai` (or another
   unused subdomain; the assistant's `in.avansa.ai` and `mail.avansa.ai` were
   removed from Resend before). Turn on **sending and receiving**. Add the
   records Resend shows (SPF TXT, DKIM TXT, the receiving MX) at the DNS
   provider for avansa.ai, and wait for **Verified**. Add a DMARC TXT at
   `_dmarc.mail.business.avansa.ai` (`v=DMARC1; p=none;` to start) so Gmail
   and Yahoo accept bulk mail.
2. **Inbound webhook.** Resend > Webhooks > Add: URL
   `https://api.avansa.ai/api/v1/email/inbound`, event `email.received`.
   Copy its signing secret.
3. **Events webhook.** Add another: URL `https://api.avansa.ai/api/v1/email/events`,
   events `email.bounced` and `email.complained`. Copy its secret (each
   webhook has its own).
4. **Railway variables** (API service): `CUSTOMER_EMAIL_DOMAIN`,
   `RESEND_INBOUND_WEBHOOK_SECRET`, `RESEND_EVENTS_WEBHOOK_SECRET`,
   `EMAIL_LINK_SECRET` (`openssl rand -hex 32`; rotating it breaks
   unsubscribe links already sent). `WEBHOOK_URL` must be the API's public
   origin (it already is for Vapi). Deploy.
5. **Check it.** Each business's reply address is
   `reply+<settings_json.email_reply_token>@CUSTOMER_EMAIL_DOMAIN` (the token
   is created the first time the business sends). From your own email, write
   to that address for a test business: within a minute the Inbox shows an
   Email conversation with the AI's draft. Send it, and check it arrives
   threaded under your email.

**When a customer's email doesn't show up:** Resend > Emails > Receiving shows
whether it arrived. The API logs `email_inbound.handled` with an outcome:
`unproven` (the sender's DKIM/DMARC failed: forwarded or spoofed mail is
ignored on purpose), `not_ours` (sent to an address without a known token),
`duplicate`, `unsubscribed` (they asked us to stop), `drafted`, `sent`,
`send_failed` (kept as a draft), `ai_failed` (the owner was alerted).

**Unsubscribe list:** `email_unsubscribes`, per business. Links, "stop
emailing me" replies, bounces and spam complaints all add to it; nothing
removes from it (re-subscribing would need the person's own opt-in).

