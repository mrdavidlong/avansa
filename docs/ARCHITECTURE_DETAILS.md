# Avansa Architecture — Deep Dive

**Interview prep companion to [ARCHITECTURE.md](ARCHITECTURE.md).** Covers agentic AI internals, state management, data flows, and exact code locations.

---

## Table of Contents

1. [Agent Runtime — LangGraph ReAct](#agent-runtime)
2. [Conversation State & Agent Memory](#conversation-state)
3. [DB → System Prompt: How Config Becomes Context](#db-to-system-prompt)
4. [Tool Injection — ContextVar Pattern](#tool-injection)
5. [The Five Tools](#five-tools)
6. [Availability Algorithm](#availability-algorithm)
7. [Data Flows](#data-flows)
8. [Agent-to-Agent Communication](#agent-to-agent)
9. [Vapi vs. Chat: Same Tools, Different Runtime](#vapi-vs-chat)
10. [Vapi Webhook Flow](#vapi-webhook-flow)
11. [Data Model — Full ER Notes](#data-model)
12. [Key File Index](#file-index)

---

## 1. Agent Runtime — LangGraph ReAct {#agent-runtime}

**Q: What kind of LangGraph graph do we use?**

We use the prebuilt `create_react_agent` from `langgraph.prebuilt` — **not** a custom `StateGraph`. Internally it wires a 3-node graph automatically:

```
┌──────────────────────────────────────────────────────┐
│               LangGraph ReAct Graph                  │
│                                                      │
│  [__start__] ──► agent_node ──┬──► tools_node ───┐   │
│                               │                  │   │
│                               │    (tool results │   │
│                               │     appended)    │   │
│                               └──────────────────┘   │
│  [__end__] ◄── agent_node (AIMessage, no tool calls) │
└──────────────────────────────────────────────────────┘
```

- **`agent_node`**: Calls the LLM with the current message list. If the LLM returns tool_call blocks in the AIMessage, execution flows to `tools_node`. If no tool calls, the graph terminates.
- **`tools_node`**: Executes all tool calls from the latest AIMessage in parallel. Appends a `ToolMessage` per call. Loops back to `agent_node`.
- The loop repeats until `agent_node` produces an AIMessage with no tool calls.

**Wiring code** — `api/app/agents/graph.py:204`:
```python
agent = create_react_agent(
    model=_build_llm(),
    tools=get_tools(booking_enabled=booking_on),   # graph.py:206 — per-business toolset
    prompt=system_prompt,
)
lc_messages = _db_messages_to_langchain(prior_messages)   # graph.py:211
lc_messages.append(HumanMessage(content=user_message))
result = await agent.ainvoke({"messages": lc_messages})   # graph.py:214
```

**No LangGraph checkpointer.** State is reconstructed from PostgreSQL on every turn (`graph.py:156-159` docstring; reconstruction at `graph.py:211`). This keeps V1 simple: no Redis or external checkpoint store required.

---

**Q: How does the tool-use loop work — how does the agent decide *which* tool to call?**

We never parse text to guess intent. Tool selection is **native function calling** handled inside the LLM, and the loop is driven by LangGraph inspecting structured fields on the model's response:

1. **Bind + advertise.** `create_react_agent` calls `model.bind_tools(tools)` under the hood. Each `@tool`-decorated function's signature and docstring become a JSON-schema tool definition sent to the LLM on every request. The docstrings *are* the selection instructions — e.g. `create_lead`'s docstring says "Call this after collecting the customer's name, phone number, and the service they need" (`tools/lead_tools.py:27`).
2. **Model emits tool calls.** When the LLM decides a tool is needed, it returns an `AIMessage` whose `.tool_calls` is a populated list of `{name, args, id}` objects (OpenAI `tool_calls` / Anthropic `tool_use` blocks, normalized by LangChain). When it's done, it returns an `AIMessage` with an empty `.tool_calls` and plain text content.
3. **LangGraph routes on that field.** The prebuilt graph's conditional edge (`tools_condition`) checks `last_message.tool_calls`: non-empty → go to `tools_node`; empty → go to `__end__`. *That boolean is the entire "which path" decision* — no regex, no manual JSON parsing in our code.
4. **`tools_node` executes + appends.** It runs each requested tool (in parallel if the model emitted several), wraps each return value in a `ToolMessage` tagged with the matching `tool_call_id`, and appends them to the message list. Control loops back to `agent_node`, which calls the LLM again — now with the tool results in context.
5. **Repeat until settled.** The cycle runs until the model emits a tool-call-free `AIMessage`. We pull the final reply out of `result["messages"][-1]` and unwrap any Anthropic content-block list with `_extract_text` (`graph.py:66`).

So our code's only jobs are: define the tools, bind them, kick off `agent.ainvoke`, and read the last message. The ReAct "reason → act → observe → repeat" loop is owned by LangGraph; tool *choice* is owned by the model.

**LLM selection** — `api/app/agents/graph.py:29`:
```python
def _build_llm() -> BaseChatModel:
    if settings.llm_provider == "anthropic":
        return ChatAnthropic(model=settings.chat_model, temperature=0.5, max_tokens=1024)
    return ChatOpenAI(model=settings.chat_model, temperature=0.5, max_tokens=1024)
```
Controlled by `LLM_PROVIDER` env var (`openai` default, `anthropic` optional). `settings.chat_model` resolves to `openai_chat_model` or `anthropic_chat_model` per provider — distinct from `voice_model` (used by Vapi-rendered assistants in `agent_config_service.py`) so chat and voice can be tuned independently.

**How many agents?**

| Agent type | Active | Where |
|-----------|--------|-------|
| `concierge` | **Yes** — runs LangGraph ReAct per chat turn | `graph.py:141` |
| `qualification` | No (V1.5) | `agents` table only |
| `booking` | No (V1.5) | `agents` table only |
| `followup` | No (V1.5, Inngest job) | `agents` table only |

The `agents` table supports multiple types per business, but in V1 only the concierge row drives a live graph.

---

## 2. Conversation State & Agent Memory {#conversation-state}

**Q: Where is the agent's memory stored?**

There is **no separate "memory store."** Memory *is* the PostgreSQL conversation
record. No Redis, no in-memory cache, no vector "memory" index, no LangGraph
checkpointer. Both the chat agent and the phone agent read and write the same
tables. Memory lives in five tiers:

| Memory tier | Column / Table | What's stored | When updated | Lifetime |
|-----------|---------------|---------------|--------------|----------|
| **Working memory** (turn-by-turn dialogue) | `messages` rows (FK → `conversations`) | Every customer ↔ AI utterance as ordered, append-only rows (`sender_type`, `body`, `created_at`) | After each turn (chat) or all at once at end-of-call (voice) | Lives with the conversation |
| **Scratch / slot memory** | `conversations.state_json → last_offered_slots` | Up to 6 slot objects: `{label, service_name, provider_id, start_time}` | When `get_availability` tool runs | Overwritten each availability lookup |
| **Prompt snapshot** | `conversations.system_prompt` | The exact prompt string the model saw this turn (audit/debug) | Start of each chat turn; from transcript at end-of-call | Last write wins |
| **Long-term / cross-conversation memory** | `leads.intake_json`, `leads.conversation_summary`, `customers` | Structured intake facts, a 2–4 sentence call summary, and the customer identity (name/phone/address) | When `create_lead` / `update_lead_intake` tools run, and at end-of-call | Persists across separate conversations |
| **Audit memory** | `tool_logs` rows | Every tool call: name, inputs, output, error | On every tool invocation (`write_tool_log`) | Append-only |
| Lead / customer links | `conversations.lead_id`, `.customer_id` | UUID FKs joining a conversation to its lead + customer | When `create_lead` tool runs | — |
| Channel + status | `conversations.channel`, `.status` | `"chat"` / `"phone"`, `"open"` / `"closed"` | On create and on end-of-call | — |

**State reconstruction per turn** — `api/app/agents/graph.py:54`:
```python
def _db_messages_to_langchain(db_messages: list[Message]) -> list[BaseMessage]:
    for msg in db_messages:
        if msg.sender_type == "customer":
            result.append(HumanMessage(content=msg.body))
        elif msg.sender_type in ("ai", "owner"):
            result.append(AIMessage(content=msg.body))
    # tool/system messages live in tool_logs, not injected here
```

Called from `run_chat_turn` at `graph.py:211`:
```python
lc_messages = _db_messages_to_langchain(prior_messages)
lc_messages.append(HumanMessage(content=user_message))
result = await agent.ainvoke({"messages": lc_messages})
```

**`state_json` structure** (written by `get_availability`, read by `_build_conversation_state_prompt`):
```json
{
  "last_offered_slots": [
    {
      "label": "Thursday May 15 at 10:00 AM",
      "service_name": "AC Tune-Up",
      "provider_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
      "start_time": "2026-05-15T17:00:00+00:00"
    },
    { "label": "Friday May 16 at 2:00 PM", "..." : "..." }
  ]
}
```

**Why `state_json` for slots?** Vapi dispatches each tool call as a separate HTTP request — it doesn't replay prior tool results in the next tool call. When the customer says "I'll take option 2", Vapi calls `create_booking` with no context of what options were offered. The slots are read from `state_json` at the start of the next turn and injected into the system prompt so the agent knows `"option 2" → provider_id=X, start_time=Y`. See `_build_conversation_state_prompt` at `graph.py:80` (slot read at `graph.py:130`).

---

**Q: How far back does the agent remember? Is there a context window or truncation?**

**Within one conversation: the agent remembers the entire history — there is no
window, no truncation, and no rolling summary in V1.** Every chat turn rebuilds
the *full* message list from the first message onward and hands all of it to the
model:

```python
# api/app/api/v1/chat.py:97 — load EVERY prior message, oldest-first
prior_result = await db.execute(
    select(Message)
    .where(Message.conversation_id == conversation.id)
    .order_by(Message.created_at)          # no LIMIT, no offset
)
prior_messages = prior_result.scalars().all()
```

Those rows are converted to LangChain messages and replayed in full on each turn
(`graph.py:211`). So "how far back" = **back to the very first turn of the
conversation, every time.** The practical ceiling is the model's context window
(and our `max_tokens=1024` *output* cap), not any application-level cutoff. A
sliding window or recursive summarization is a known V1.5 task for very long
threads — deliberately deferred to keep behavior predictable for the pilot.

**Across conversations: memory is selective and goes through the lead/customer
records, not the raw transcript.** A returning caller is matched by phone number
in `create_lead` (`tools/lead_tools.py:83`), which reuses the existing
`Customer` row. Durable facts about them live in `leads.intake_json` and the
`leads.conversation_summary` (a 2–4 sentence past-tense recap). A brand-new
conversation does **not** automatically replay an old conversation's messages
into the prompt — it starts with an empty message list and pulls long-term
context only via tools and the `_build_conversation_state_prompt` injection.

---

**Q: Web chat — how long does the agent keep "remembering" in the browser? What
survives a new tab, a new window, or a laptop reboot?**

Server-side a conversation lives forever (it's just Postgres rows). The thing
that decides whether the *agent* keeps remembering is whether the **browser still
holds the `conversation_id`** to send back. In V1 the widget keeps that id in
**React in-memory state only** — there is **no `localStorage`, no
`sessionStorage`, and no cookie** (`web/app/app/widget/page.tsx:49`):

```ts
const [conversationId, setConversationId] = useState<string | null>(null);
```

Flow: the first `POST /chat/message` is sent with `conversation_id: null`, so
the server creates a fresh `Conversation` (`chat.py:86`) and returns its id; the
widget stores that id and includes it on every subsequent message
(`page.tsx:121`), which makes the server reload the **full** prior history
(`chat.py:97`). The moment that in-memory id is lost, the next message starts a
brand-new conversation with empty history.

| Scenario | Agent remembers? | Why |
|---|---|---|
| Same tab, keep chatting | ✅ Full history | `conversationId` stays in React state; server replays all prior `messages` each turn |
| Minimize/close the widget bubble and reopen (same page) | ✅ Yes | The open/close toggle is just UI visibility (`open` state) — the conversation state is untouched |
| Refresh / reload the page | ❌ Fresh start | React state is wiped → `conversationId` resets to `null` → next message creates a new `Conversation` |
| Open a **new tab** | ❌ No | Separate document, separate JS context, its own `null` state — nothing is shared |
| Open a **new window** | ❌ No | Same as a new tab |
| Turn the laptop off and back on | ❌ No | The page is gone; a fresh load = a brand-new conversation |

**Key consequence:** the old conversation's `messages` are never deleted on the
server, but the widget has **no mechanism to reconnect** to a previous
`conversation_id` once the browser drops it — so from the visitor's perspective
that history is orphaned. (The greeting that re-appears on reload is rendered
client-side from `GET /chat/config` and is **not** persisted as a `Message`, so
it never becomes part of the replayed history either.)

Unlike phone, web chat has no phone number to match on, so a refreshed/return
web visitor is effectively anonymous — they are **not** re-linked to their prior
`Customer`/`Lead`, and none of the cross-conversation memory above applies. If we
later want web sessions to survive a reload or a return visit, the fix is to
persist `conversation_id` in `localStorage` (and, for cross-device continuity,
fold it into the lead/customer identity layer) — a deliberate V1.5 item.

---

**Q: Chat vs. phone — where does the "live" memory of an in-progress call live?**

| | **Chat agent** | **Phone agent (Vapi)** |
|---|---|---|
| Who holds working memory *during* the conversation | Our DB. Each `POST /chat/message` persists the inbound row, runs the agent, persists the outbound row (`chat.py:104–131`). | **Vapi's runtime**, in-memory, for the duration of the call. Vapi runs the LLM loop and only calls our server when a *tool* fires (`run_vapi_tool_call`, `graph.py:237`). |
| When the transcript hits our DB | Immediately, turn by turn. | **All at once at `end-of-call-report`** (`vapi.py:400`), which writes every utterance as `Message` rows and snapshots the system prompt. |
| Mid-call cross-tool memory | `state_json` + DB messages between turns. | `conversations.state_json` only — Vapi gives each tool call a fresh HTTP request with no prior tool output, so anything one tool needs to tell the next (e.g. offered slots) is parked in `state_json` and re-injected via the system prompt. |

The consequence worth knowing for interviews: during a voice call, if you query
our DB you will see **zero `messages` until the call ends** — the live memory is
inside Vapi. That's also why `ensure_lead_summary(..., force=True)` runs in the
end-of-call handler (`vapi.py:469`): it's the first moment the full transcript is
canonical on our side.

---

**Q: How long is memory retained?**

- **`messages`, `tool_logs`, `leads`, `customers`:** retained for the life of
  the business record in Postgres. In V1 there is **no automatic purge job** —
  the 7-day transcript-deletion policy described in
  [ARCHITECTURE.md §11](ARCHITECTURE.md#11-security-and-privacy) is a stated
  privacy commitment that is **not yet enforced by code**. (A scheduled
  Inngest/cron purge of `messages` older than 7 days is the planned
  implementation; flagged here so the doc doesn't overstate current behavior.)
- **Raw call audio:** never stored. We persist Vapi's text transcript only.
- **Application logs:** rotated after `LOG_RETENTION_DAYS` (default 30,
  `core/config.py:32`) — separate from conversation memory.

---

**Q: Planned — how will a returning customer keep continuity (e.g. reschedule/cancel
across sessions)? (V1.5 TODO)**

Today a returning customer in a *new* conversation cannot reschedule or cancel, because
reschedule/cancel and the booking-state injection all key off `conversation.lead_id`
(`booking_tools.py` reschedule/cancel fall back to it; `_build_conversation_state_prompt`
at `graph.py:87` only loads the booking for the current conversation's lead). On a fresh
conversation that field is `null`.

**Agreed direction:** make the **phone number** the durable, channel-symmetric identity key
(it already matches the `Customer` row in `create_lead`, `lead_tools.py:82`). When the agent
has the caller's phone — auto-supplied via caller ID on **phone**, asked for in-chat on
**webchat** — look up the business-scoped customer's most recent open lead + active booking
and link them onto the current conversation, so the existing reschedule/cancel paths work.
This intentionally yields **many conversations → one lead/booking**. Memory load is hybrid:
full thread replay within one live session (already happens), summary + structured
lead/booking state for a phone-identified returning customer (not a verbatim replay).
Browser `localStorage` conversation-resume is a separate, optional same-device nicety —
*not* the backbone, and not required for reschedule/cancel. Because phone-only lookup is
weak auth, a lightweight verification step (e.g. name-on-file match) gates exposing or
modifying a booking (CLAUDE.md §3 trust/fallback P0). Full plan, file touch-points, and
verification steps live in `docs/BACKLOG.md` → "Returning-customer continuity."

---

## 3. DB → System Prompt: How Config Becomes Context {#db-to-system-prompt}

**Q: How does data from the database get ingested into the agent's system prompt?**

Two-layer pipeline, executed fresh on every chat turn:

```
PostgreSQL
  ├─ businesses (name, timezone, settings_json → address, description, hours)
  ├─ agents     (tone, instructions, opening_message, voice_agent_enabled)
  └─ service_catalog_items (name, duration_min, price_range_min/max)
          │
          ▼ _load_config()                    agent_config_service.py:68
          │
          ▼ render_system_prompt()            agent_config_service.py:106
   • business.name, timezone, vertical
   • settings_json → location, description
   • business hours → human-readable string (_hours_text)
   • tone → one of 3 tone_block strings      agent_config_service.py:35
   • service catalog → name + price + duration
   • agent.instructions → "Additional guidance from the owner"
   • today's date (tz-aware, skipped for Vapi deploys)
          │
          ▼ Jinja2 template render            templates/concierge.j2:1
          │
     base_system_prompt (string)
          │
          ▼ _build_conversation_state_prompt()  graph.py:77
   • existing booking (if lead already has a booking) → prevents re-booking
   • last_offered_slots from conversations.state_json → agent can confirm slot
          │
          ▼ combined if state exists            graph.py:172
     final_system_prompt
          │
          ▼ stored on conversation              graph.py:182
     conversations.system_prompt = final_system_prompt
          │
          ▼ injected as `prompt` arg            graph.py:195
     create_react_agent(model, tools, prompt=final_system_prompt)
```

**Tone blocks** (`agent_config_service.py:35`):

| `agent.tone` | Behavior |
|-------------|---------|
| `friendly_concise` | Competent dispatcher, contractions, short sentences (default) |
| `professional` | Clear, respectful, minimal small talk |
| `warm` | Empathetic, conversational |

**Vapi vs. chat system prompt** (`agent_config_service.py:125`):
- Chat: `today` date injected live per turn (fresh every message)
- Vapi deploy: `today=None` — a Liquid template expression `{{ "now" | date: "...", "tz" }}` is baked into the assistant JSON instead, so Vapi resolves the date fresh on every call without a re-deploy

---

## 4. Tool Injection — ContextVar Pattern {#tool-injection}

**Q: How do module-level tool functions access the DB session?**

LangGraph's `@tool` decorator requires functions to be module-level (not instance methods). This means they can't accept a DB session as an argument at call time. The solution: Python `ContextVar` — an async-coroutine-safe per-task context, similar to thread-local storage but for asyncio tasks.

**Definition** — `api/app/agents/context.py:26`:
```python
db_session:              ContextVar[AsyncSession] = ContextVar("agent_db_session")
current_business_id:     ContextVar[str]          = ContextVar("agent_business_id")
current_conversation_id: ContextVar[str]          = ContextVar("agent_conversation_id")
current_source:          ContextVar[str]          = ContextVar("agent_source", default="web_chat")
```

**Set/reset pattern** — `api/app/agents/graph.py:185`:
```python
token_db   = db_session.set(db)
token_biz  = current_business_id.set(business_id)
token_conv = current_conversation_id.set(conversation_id)
try:
    result = await agent.ainvoke({"messages": lc_messages})
finally:
    db_session.reset(token_db)          # always clean up, even on error
    current_business_id.reset(token_biz)
    current_conversation_id.reset(token_conv)
```

**Inside a tool** (e.g. `lead_tools.py`):
```python
db   = db_session.get()
biz  = UUID(current_business_id.get())
conv = current_conversation_id.get()
```

Each concurrent HTTP request runs in its own asyncio task with its own ContextVar frame. Two simultaneous calls for different businesses never see each other's sessions.

The same pattern is used in `run_vapi_tool_call` (`graph.py:259`) — Vapi tool calls are also scoped this way, adding `current_source.set("vapi_inbound")` so tools know which channel they're running on.

---

## 5. The Five Tools {#five-tools}

**Registry** — `api/app/agents/tools/__init__.py`:
```python
ALL_TOOLS = [search_knowledge, create_lead, get_availability, create_booking, handoff_to_human]
```

Every tool wraps its core logic in a `try/finally` that calls `write_tool_log()` → `tool_logs` table (`tools/tool_logger.py`). This creates a durable audit trail for every LLM tool invocation.

### `search_knowledge` — `tools/search_knowledge.py:35`

Queries `knowledge_chunks` using pgvector cosine similarity.

```
query → OpenAI embedding → cosine distance search on knowledge_chunks.embedding
      → top-5 chunks by similarity
      → fallback: return any chunks if no embeddings exist yet
      → return joined text
```

Writes: nothing (read-only). Used before answering questions about policies, pricing, FAQs. The `agent.use_knowledge` flag controls whether this tool is included.

### `create_lead` — `tools/lead_tools.py:16`

Inputs: `customer_name`, `customer_phone`, `service_type` (required); `urgency`, `address` (optional).

```
1. Guard: if conversation.lead_id already set → return existing lead (idempotent)
2. Customer lookup by phone (same business)
   ├─ Found: update name if changed
   └─ Not found: INSERT Customer
3. ServiceCatalogItem lookup by ilike(service_type) → may be null
4. INSERT Lead(stage="new", source=current_source, intake_json={...})
5. UPDATE conversations SET lead_id=..., customer_id=...
6. write_tool_log()
7. Return: "Lead created. lead_id=<uuid> ..."
```

### `get_availability` — `tools/booking_tools.py:126`

Inputs: `service_type`, `date_preference` (natural language: "tomorrow", "next week", "this week", day names, ISO dates).

```
1. Parse date_preference → (start_date, end_date) via _parse_date_preference()
2. ServiceCatalogItem lookup
3. NativeCalendarAdapter.get_availability(AvailabilityRequest)  ← adapters/booking/native.py:57
4. Deduplicate slots by time (multiple providers same window → show once to customer)
5. Cap at MAX_AVAILABILITY_SLOTS = 6
6. Save all offered slots to conversations.state_json["last_offered_slots"]
7. Return formatted slot list:
   "1. Thursday May 15 at 10:00 AM | provider_id=X | start_time=2026-05-15T17:00:00+00:00"
```

The agent is instructed (in the template at `concierge.j2:46`) to pass `provider_id` and `start_time` **exactly** to `create_booking` — no interpretation.

### `create_booking` — `tools/booking_tools.py:266`

Inputs: `lead_id`, `provider_id`, `service_type`, `start_time` (ISO 8601).

```
1. UUID extraction + validation (strip extra text agents sometimes add)
2. Fallback: if lead_id invalid, try conversation.lead_id
3. ServiceCatalogItem → duration_min → end_time = start_time + duration
4. Re-verify slot availability via adapter.get_availability() for that date
5. NativeCalendarAdapter.create_booking(BookingPayload)  ← adapters/booking/native.py:169
   ├─ _raise_if_overlap() — 20-min buffer check
   ├─ INSERT Booking(status="scheduled", external_system="native", sync_status="synced")
   └─ Returns BookingResult(booking_id)
6. UPDATE leads SET stage="booked"
7. write_tool_log()
8. Return: "Booking confirmed. booking_id=<uuid>, appointment: <local time>"
```

### `handoff_to_human` — `tools/messaging.py:14`

Inputs: `reason`.

```
1. write_tool_log(tool_name="handoff_to_human", input={reason})
2. Return: instruction string for agent to read aloud to customer
```

No actual call transfer in V1 — the agent delivers the message and Vapi ends the call normally. Transfer logic is V1.5.

---

## 6. Availability Algorithm {#availability-algorithm}

**File:** `api/app/adapters/booking/native.py`

**Constants** (lines 33, 38):
- `appointment_gap_min` (per-business, `settings_json`, default 0) — gap added to both sides of every existing booking, read via `business_appointment_gap_min()`
- `SLOT_INCREMENT_MIN = 30` — candidate slots generated every 30 minutes within a provider's window

**`get_availability` walkthrough** — `native.py:57`:

```
1. Load providers (all for business, or filtered by provider_id if specified)
2. Load ProviderAvailability rows
   → index: { provider_id: { weekday(0-6): [(start_time, end_time)] } }
3. Load Bookings in date range (status != "cancelled")
4. Build busy intervals per provider:
   busy[provider_id] = [(booking.start - 20min, booking.end + 20min), ...]
5. Walk each date in range:
   for cur_date in date_range:
     weekday = cur_date.weekday()
     for provider in providers:
       for (win_start, win_end) in avail_index[provider.id][weekday]:
         candidate = window_start  # datetime in business timezone
         while candidate + service_duration <= window_end:
           slot_end = candidate + duration
           skip if: slot is in the past
           skip if: outside the requested date range
           skip if: overlaps any busy interval for this provider
           else: append Slot(provider_id, candidate → UTC, slot_end → UTC)
           candidate += timedelta(minutes=30)
6. Sort by (start_time, provider_id)
7. Return all slots
   (tool layer in booking_tools.py deduplicates by time and caps at 6)
```

**Overlap check for `create_booking`** — `_raise_if_overlap`, `native.py:246`:
Same 20-min buffer, but uses a live DB query rather than in-memory state — catches any bookings created since `get_availability` ran and prevents double-booking under concurrent requests.

---

## 7. Data Flows {#data-flows}

### 7a. Web Chat → Lead → Booking

```
[Browser chat widget]
    │  POST /api/v1/chat/message
    │  { business_id, conversation_id?, message }
    ▼
[api/app/api/v1/chat.py:59]  chat_message()
    │  validate business_id
    │  get-or-create Conversation(channel="chat", status="open")
    │  load prior Message rows (ordered by created_at)
    │  INSERT Message(direction="in", sender_type="customer", body=message)
    ▼
[api/app/agents/graph.py:141]  run_chat_turn()
    │  AgentConfigService.render_system_prompt()   → base prompt
    │  _build_conversation_state_prompt()          → state layer
    │  combine → final_system_prompt
    │  conversations.system_prompt = final_system_prompt
    │  set ContextVars (db_session, business_id, conversation_id)
    │  create_react_agent(llm, ALL_TOOLS, prompt)
    │  ainvoke({ messages: [prior history + HumanMessage(user_message)] })
    │
    │  ┌─ Agent ReAct loop ──────────────────────────────────────────┐
    │  │  agent_node: LLM decides to call create_lead               │
    │  │  tools_node: create_lead() → INSERT Customer + Lead        │
    │  │  agent_node: LLM decides to call get_availability          │
    │  │  tools_node: get_availability() → slots, state_json saved  │
    │  │  agent_node: LLM decides to call create_booking            │
    │  │  tools_node: create_booking() → INSERT Booking             │
    │  │  agent_node: LLM produces final reply (no tool calls)      │
    │  └────────────────────────────────────────────────────────────┘
    │
    │  extract reply text (_extract_text, graph.py:63)
    ▼
[chat.py:123]  INSERT Message(direction="out", sender_type="ai", body=reply)
    ▼
[Browser]  { reply: "...", conversation_id: "..." }
```

### 7b. Voice Call (Vapi) → Lead → Booking

```
[Customer dials Vapi phone number]
    │
    │  Vapi → POST /api/v1/vapi/webhook
    │          { type: "assistant-request", call: { metadata: { business_id } } }
    ▼
[api/app/api/v1/vapi.py:196]
    │  extract business_id from call.metadata
    │  AgentConfigService.render_vapi_assistant() → full assistant JSON
    │  Return 200 { assistant: { model, voice, tools, firstMessage, ... } }
    ▼
[Vapi manages the live LLM conversation with the caller]
[Vapi's LLM is the same model (OpenAI/Anthropic) — Vapi hosts the context]
    │
    │  Vapi LLM decides to call a tool:
    │  Vapi → POST /api/v1/vapi/webhook
    │          { type: "tool-calls", toolCallList: [{ name, arguments }] }
    ▼
[vapi.py:220]
    │  _get_or_create_conversation(call_id, channel="phone")  ← vapi.py:133
    │  for each tool_call:
    │    run_vapi_tool_call(business_id, conversation_id, tool_name, inputs)
    ▼
[graph.py:225]  run_vapi_tool_call()
    │  set ContextVars (db, business_id, conversation_id, source="vapi_inbound")
    │  tool_map[tool_name].ainvoke(inputs)
    │  return str(result)
    ▼
[vapi.py]  Return 200 { results: [{ toolCallId, result }] }
    ▼
[Vapi delivers result to its LLM, conversation continues]
    │
    │  Call ends:
    │  Vapi → POST /api/v1/vapi/webhook
    │          { type: "end-of-call-report", artifact: { transcript, messages } }
    ▼
[vapi.py:361]
    │  find Conversation by external_thread_id = call_id
    │  conversation.status = "closed"
    │  for each message in transcript:
    │    role == "system"    → conversation.system_prompt = content
    │    role == "user"      → INSERT Message(direction="in", sender_type="customer")
    │    role == "assistant" → INSERT Message(direction="out", sender_type="ai")
```

---

## 8. Agent-to-Agent Communication {#agent-to-agent}

**V1: none.** There is exactly one LangGraph graph running in V1 — the concierge ReAct agent. The four agent types in the `agents` table (`concierge`, `qualification`, `booking`, `followup`) represent future specialization, not current multi-agent routing.

**How "agents" share state in the current design:**

```
concierge agent   ──► tool calls ──► PostgreSQL DB ◄── (future) followup job
                                          │
                                   shared: leads, bookings,
                                   customers, conversations, tool_logs
```

They don't call each other — they share state via DB rows. The followup agent (V1.5) is planned as an Inngest background job that reads `leads` and `followups` tables, not a conversational LangGraph graph. No inter-graph messaging protocol needed.

---

## 9. Vapi vs. Chat: Same Tools, Different Runtime {#vapi-vs-chat}

| Aspect | Web Chat | Vapi Voice |
|--------|----------|------------|
| LLM host | Our FastAPI server via LangGraph | Vapi's infrastructure |
| Tool execution | LangGraph `tools_node` (within `ainvoke`) | HTTP webhook per tool call to our server |
| Message persistence | After each turn in `chat.py` | Batch at `end-of-call-report` |
| Conversation creation | `chat.py:75` | `vapi.py:133` (`_get_or_create_conversation`) |
| System prompt | Rendered fresh every turn (live date) | Rendered at deploy time + Liquid `{{ "now" | date }}` for date |
| `last_offered_slots` | Written by tool turn N, read turn N+1 via `state_json` | Written when tool-calls webhook fires, read when next tool-calls webhook fires |
| History reconstruction | DB messages → LangChain objects on every turn | Vapi maintains its own in-memory history; transcript persisted at end |
| Max tokens | 1024 (`graph.py:38`) | 300 (`agent_config_service.py:295`) — shorter for latency |

The single tool implementation (`tools/booking_tools.py`, etc.) runs identically for both surfaces. The `current_source` ContextVar (`"web_chat"` vs `"vapi_inbound"`) lets tools tag `tool_logs` and `leads.source` with the originating channel.

---

## 10. Vapi Webhook Flow {#vapi-webhook-flow}

**Endpoint:** `POST /api/v1/vapi/webhook` — `api/app/api/v1/vapi.py:159`

**Security** (`vapi.py:117`): HMAC-SHA256 signature verification via `X-Vapi-Signature` header against `settings.vapi_webhook_secret`. Skipped in `ENV=dev`.

**Message type routing:**

| `message.type` | Handler line | Action |
|---------------|-------------|--------|
| `assistant-request` | 196 | Render & return assistant JSON inline |
| `tool-calls` | 220 | Execute each tool, return results array |
| `end-of-call-report` | 361 | Persist transcript, close conversation |
| `status-update` | 423 | Update `conversation.status` |
| `hang`, `speech-update`, other | 450 | Return `{}` 200 OK |

**`assistant-request` detail (`vapi.py:196`):**

Vapi sends this when a call comes in and needs to know which assistant to use. We return the full assistant JSON on-the-fly (not a stored assistant ID) so settings changes take effect on the next call without a re-deploy:
```python
business_id = _business_id_for_vapi_message(message, db)  # vapi.py:73
assistant   = await _config_svc.render_vapi_assistant(business_id, db)
return {"assistant": assistant}
```

**`deploy_to_vapi` vs. on-the-fly `assistant-request` — two modes:**
1. `POST /api/v1/agents/deploy` → `AgentConfigService.deploy_to_vapi()` (`agent_config_service.py:343`) — pushes a named assistant to Vapi Management API; stores `vapi_assistant_id` in `business.settings_json`. Used for Vapi-provisioned phone numbers where Vapi needs a stable assistant reference.
2. On-the-fly `assistant-request` — returns full JSON inline per call. No stored assistant needed. Used for testing and dynamic routing.

---

## 11. Data Model — Full ER Notes {#data-model}

All tables have `business_id` FK + index for tenant isolation.

```
Business (22222222-...)
 ├── settings_json: { address, description, hours, booking_adapter,
 │                    vapi_assistant_id, vapi_deployed_at, vapi_voice,
 │                    vapi_phone_number (E.164), vapi_phone_number_id }
 ├── Users  (role: owner | staff)
 ├── Agents (type: concierge | qualification | booking | followup)
 │    └── tone, instructions, opening_message, voice_agent_enabled, use_knowledge
 ├── ServiceCatalogItems
 │    └── duration_min, price_range_min/max, intake_schema_json
 ├── Providers
 │    ├── calendar_external_id (Google Calendar)
 │    └── ProviderAvailability (weekday 0-6, start_time, end_time, exceptions_json)
 ├── Customers  (deduped by phone per business)
 ├── Conversations  (channel: chat | phone)
 │    ├── external_thread_id  (Vapi call_id for phone channel)
 │    ├── system_prompt       (snapshot of rendered prompt for this turn)
 │    ├── state_json          { last_offered_slots: [...] }
 │    ├── lead_id FK  → Leads
 │    ├── customer_id FK → Customers
 │    └── Messages  (direction: in|out, sender_type: customer|ai|owner)
 ├── Leads  (stage: new | qualified | booked; source: phone | web_chat)
 │    ├── intake_json  { service_type, urgency, address }
 │    └── Bookings  (status: scheduled | completed | cancelled | no_show)
 │         ├── external_system: native | google_calendar
 │         └── sync_status: pending | synced | error
 ├── KnowledgeSources  (pdf | url | text; status: indexed | pending | failed)
 │    └── KnowledgeChunks  (content, embedding vector(1536), metadata_json)
 └── ToolLogs  (tool_name, input_json, output_json, error)  — append-only audit
```

**Key design decisions:**
- `Conversation.state_json` is the only mutable mid-conversation JSONB — everything else is append-only rows.
- `messages.tool_calls_json` stores raw tool call blobs from the LLM (for replay/debug) but tools are not re-executed from it.
- `Booking.external_system = "native"` distinguishes our DB from future Google Calendar / Housecall Pro bookings.
- `Lead.stage` is the primary funnel metric: `new → booked` is the V1 conversion event.
- `ToolLog` is append-only — never update or delete rows. It's the audit trail.

---

## 12. Key File Index {#file-index}

| What | File | Line |
|------|------|------|
| LangGraph agent wiring | `api/app/agents/graph.py` | 204 |
| `run_chat_turn` entry point | `api/app/agents/graph.py` | 144 |
| `run_vapi_tool_call` entry point | `api/app/agents/graph.py` | 237 |
| **Memory: full-history reload (chat)** | `api/app/api/v1/chat.py` | 97 |
| **Memory: DB messages → LangChain replay** | `api/app/agents/graph.py` | 54 |
| **Memory: conversation-state prompt builder** | `api/app/agents/graph.py` | 80 |
| **Memory: voice transcript persisted at end-of-call** | `api/app/api/v1/vapi.py` | 400 |
| **Long-term memory: lead summary generator** | `api/app/agents/summarize.py` | 43 / 133 |
| `_build_llm` (LLM selection) | `api/app/agents/graph.py` | 29 |
| ContextVar definitions | `api/app/agents/context.py` | 26 |
| `get_tools(booking_enabled)` toolset | `api/app/agents/tools/__init__.py` | 7 |
| `create_lead` tool | `api/app/agents/tools/lead_tools.py` | 19 |
| `update_lead_intake` tool | `api/app/agents/tools/lead_tools.py` | 429 |
| `get_availability` tool | `api/app/agents/tools/booking_tools.py` | 253 |
| `create_booking` tool | `api/app/agents/tools/booking_tools.py` | 486 |
| `handoff_to_human` tool | `api/app/agents/tools/messaging.py` | 15 |
| `search_knowledge` tool | `api/app/agents/tools/search_knowledge.py` | 41 |
| Tool logger (audit memory) | `api/app/agents/tools/tool_logger.py` | 16 |
| `AgentConfigService` class | `api/app/agents/config/agent_config_service.py` | 71 |
| `render_system_prompt` | `api/app/agents/config/agent_config_service.py` | 106 |
| `render_vapi_assistant` | `api/app/agents/config/agent_config_service.py` | 145 |
| `deploy_to_vapi` | `api/app/agents/config/agent_config_service.py` | 343 |
| Tone block strings | `api/app/agents/config/agent_config_service.py` | 35 |
| Jinja2 concierge template | `api/app/agents/config/templates/concierge.j2` | 1 |
| `NativeCalendarAdapter` class | `api/app/adapters/booking/native.py` | 48 |
| `get_availability` algorithm | `api/app/adapters/booking/native.py` | 57 |
| `create_booking` (adapter) | `api/app/adapters/booking/native.py` | 169 |
| `business_appointment_gap_min()` | `api/app/models/__init__.py` | 104 |
| `SLOT_INCREMENT_MIN = 30` | `api/app/adapters/booking/native.py` | 38 |
| `_raise_if_overlap` | `api/app/adapters/booking/native.py` | 246 |
| `BookingAdapter` ABC | `api/app/adapters/booking/base.py` | top |
| Vapi webhook handler | `api/app/api/v1/vapi.py` | 159 |
| `assistant-request` handler | `api/app/api/v1/vapi.py` | 196 |
| `tool-calls` handler | `api/app/api/v1/vapi.py` | 220 |
| `end-of-call-report` handler | `api/app/api/v1/vapi.py` | 361 |
| `_get_or_create_conversation` | `api/app/api/v1/vapi.py` | 133 |
| `chat_config` endpoint | `api/app/api/v1/chat.py` | 26 |
| `chat_message` endpoint | `api/app/api/v1/chat.py` | 59 |
| All DB models | `api/app/models/__init__.py` | top |
