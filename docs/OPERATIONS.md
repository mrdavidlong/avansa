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
uv run python scripts/seed_prospects.py   # prospect demos (golf, dental, tax); prod-safe, see its docstring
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

Once LangSmith is enabled (§4), step 4 also gives you a visual step-by-step trace
of the reasoning between tool calls — but `tool_logs` remains the durable record.

---

## 4. Tracing and evaluation

### Tracing — start with LangSmith
Recommendation and rationale are in [ARCHITECTURE.md §11](ARCHITECTURE.md); the
operational how-to:

1. Set three env vars (already in `.env.example`), in dev and/or prod:
   `LANGCHAIN_TRACING_V2=true`, `LANGCHAIN_API_KEY=<key>`,
   `LANGCHAIN_PROJECT=avansa-{env}`. LangChain/LangGraph auto-instrument, so
   chat-agent runs appear with no code change.
2. Small follow-up to make traces filterable by tenant: pass
   `config={"metadata": {"business_id": …, "conversation_id": …}, "run_name": …}`
   into `agent.ainvoke(...)` in [`graph.py`](../api/app/agents/graph.py).
3. **Caveat:** voice runs *inside Vapi*, so LangSmith traces the **web-chat** runs
   and the tool-call webhooks — not the spoken reasoning (that stays in Vapi).

**Alternatives** if data-ownership/cost matter more than convenience: **Langfuse**
(open-source, self-hostable) is the strongest fallback; **Arize Phoenix** (OSS,
local-first) is good for RAG/eval; **Helicone** is the lowest-effort proxy option.

### Testing & evaluation — by layer

There is **no golden-conversation set and no evaluation harness today.** What
exists is a strong *deterministic* test suite (328 tests) that covers the
lower layers; the conversation-level and quality layers are the gap. The plan
below is organized by layer so it's clear what each catches and what's already
built.

| Layer | What it checks | Today | Where |
|---|---|---|---|
| **1. Tool logic** | Each tool's behavior in isolation, no LLM (availability math, overlap/gap, lead writes, SMS opt-out) | ✅ **Exists** — many tests incl. regressions | `api/tests/agents/test_booking_tools.py`, `test_lead_tools.py`, `test_native_adapter.py`, `test_send_booking_link.py`, `test_summarize.py` |
| **2. Prompt rendering** | The rendered `concierge.j2` contains/omits the right instructions per booking mode/tone (e.g. doesn't invent booking links, doesn't ask for a time in `none` mode) | ✅ **Exists** | `api/tests/agents/test_agent_config_service.py` |
| **3. Runtime plumbing** | `run_chat_turn` wiring, ContextVars, the deterministic availability pre-fetch — **with the LLM mocked** (`_build_llm → object()`, `create_react_agent → FakeAgent`) | ⚠️ **Partial** — one file, LLM stubbed | `api/tests/agents/test_graph_availability_refinement.py` |
| **4. Golden conversations** | Representative *multi-turn* scripts run end-to-end, asserting the **right tools fire and the right outcome is reached** (lead created, correct slot booked, handoff on out-of-scope) | ❌ **Missing** | *planned — see below* |
| **5. Response quality (LLM-as-judge)** | Tone, accuracy, and rule-following graded over the golden set, tracked across prompt changes | ❌ **Missing** | *planned* |
| **6. Outcome metrics** | Booking-completion rate, handoff rate, tool calls per conversation from `tool_logs` | ❌ **Missing** (needs the tool-log viewer) | *planned* |

**Plan for the missing layers (in build order):**

1. **Golden set (layer 4) — start here.** Create `api/tests/golden/` with a small
   set of representative conversation scripts as fixtures (JSON/YAML), one per key
   flow: happy-path calendar booking, reschedule, cancel, out-of-scope → handoff,
   `booking_link` mode, `none` mode (message-taker), and a knowledge question.
   Each fixture lists the customer turns and the **expected tool sequence +
   outcome**. Run them through `run_chat_turn`. Two modes: a deterministic
   `FakeAgent` that scripts tool calls (fast, in CI on every push, extends the
   existing pattern in `test_graph_availability_refinement.py`), and a **real-model**
   run gated behind an API key (nightly, not per-push) to catch actual model
   regressions.
2. **LLM-as-judge (layer 5).** Feed each golden transcript to a grading model with
   a rubric (tone, factual accuracy, followed booking rules, no invented facts).
   Track scores over time in **Braintrust** or **Arize Phoenix** (LangSmith can do
   this too), so a prompt change that lowers quality is visible.
3. **Outcome metrics (layer 6).** Once the tool-log viewer exists, roll up
   booking-completion and handoff rates from `tool_logs` as a live quality signal.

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
| **Google-calendar changes stop syncing into Avansa** | The watch subscription lapsed (see ARCHITECTURE.md §6 "Known limitation"), or `WEBHOOK_URL` isn't a public HTTPS URL | Reconnect Google (or `POST /integrations/google/subscribe`); ensure `WEBHOOK_URL` is set (ngrok in dev). Outbound Avansa→Google still works meanwhile. |
| **Vapi/Twilio can't reach local dev** | No public tunnel to `localhost:8000` | Run `ngrok http 8000` and set `WEBHOOK_URL` to its HTTPS URL + the provider's webhook config. |
| **CORS errors from the dashboard in prod** | `CORS_ORIGINS` still points at localhost | Set it to the real dashboard origin (Railway Variables). |
| **`make dev` can't connect to Postgres (dev)** | Postgres not running, or a second Postgres install shadowing it on `PATH` | `brew services start postgresql@18`; remove any other Postgres (Postgres.app, etc.) to avoid PATH conflicts (README). |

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
- **LangSmith tracing** — opt-in via env vars, not wired in code.
- **Agent evaluation harness** — nothing scores agent quality automatically.
- **7-day transcript purge** — policy only; transcripts kept indefinitely.
- **Follow-up sending** — the `followups` table + review API exist, but nothing
  generates or sends them.
- **Google Calendar subscription auto-renew** — renewal piggy-backs on incoming
  pings; a proactive job is needed so inbound sync can't silently lapse.
