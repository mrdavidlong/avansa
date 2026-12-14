# Avansa Architecture — Deep Dive

**Companion to [ARCHITECTURE.md](ARCHITECTURE.md).** Internals of the agent
system: how an agent is authored, how a conversation runs, how memory works, the
data flows, and the exact code locations. For running/debugging the system see
[OPERATIONS.md](OPERATIONS.md).

---

## Table of Contents

1. [Agent Authoring Lifecycle](#agent-authoring)
2. [Agent Runtime — LangGraph ReAct](#agent-runtime)
3. [Conversation State & Agent Memory](#conversation-state)
   · [3b. Conversation sentiment](#conversation-sentiment)
   · [3c. Conversation escalation](#conversation-escalation)
4. [DB → System Prompt: how config becomes context](#db-to-system-prompt)
5. [Tool Injection — the ContextVar pattern](#tool-injection)
6. [The Tools](#tools)
7. [Availability Algorithm](#availability-algorithm)
8. [Data Flows](#data-flows)
9. [Multi-agent: today and the latency tradeoff](#agent-to-agent)
10. [Vapi vs. Chat: same tools, different runtime](#vapi-vs-chat)
11. [Vapi Webhook Flow](#vapi-webhook-flow)
12. [Data Model — full field notes](#data-model)
13. [Key File Index](#file-index)

Line references point at the code as of this writing; if one is off by a few
lines, search for the named function.

---

## 1. Agent Authoring Lifecycle {#agent-authoring}

An **agent is a configuration row, not a program.** Everything an owner changes
about their receptionist is a handful of columns on the `agents` table, and those
columns become the AI's instructions on the very next conversation — no deploy,
no code.

### What's stored

One row per `(business_id, type)` — [`Agent` model, `models/__init__.py:455`](../api/app/models/__init__.py#L455).
The editable fields (exposed via `AgentUpdate` in `schemas/__init__.py`):

| Column | Meaning |
|---|---|
| `tone` | A preset personality key: `friendly_concise` (default), `professional`, `warm`. The actual prose lives server-side in `_TONE_BLOCKS`, not in the DB |
| `instructions` | Free-form owner guidance, appended verbatim at the end of the prompt |
| `intake_instructions` | Optional custom intake questions that *replace* the default intake block |
| `opening_message` | The first thing the agent says (Vapi `firstMessage` / chat greeting) |
| `use_knowledge` | Whether the `search_knowledge` tool is included |
| `voice_agent_enabled` | Whether the phone line is answered by the AI |

There is **no** `voice` or `temperature` column — voice defaults live in
`_VAPI_VOICE_DEFAULTS` (overridable via `business.settings_json.vapi_voice`), and
temperature is set in code. Booking behavior is *not* on this row — it's the
business-level `settings_json.booking_mode` (`none` / `preferred_time` /
`booking_link` / `calendar`), edited on a separate Settings tab.

### Where the defaults come from

New businesses get their agent rows from
[`ensure_default_agents()`, `scripts/seed.py:205`](../api/scripts/seed.py#L205),
which creates **all four** types (`concierge`, `qualification`, `booking`,
`followup`) but only `concierge` is ever rendered or deployed. It's idempotent
(the `uq_agents_business_type` unique constraint + a skip-if-exists check), so
re-seeding never duplicates.

> **Nuance worth knowing:** the model column default is `voice_agent_enabled=False`
> ([`models/__init__.py`](../api/app/models/__init__.py#L455)), but the seed sets
> it `True`. So a seeded demo business answers the phone by default, while a row
> created straight from the model default would not — a small inconsistency.

### The authoring loop

```
  Owner edits Settings ▸ Concierge Agent   web/app/app/settings/settings-tabs.tsx
          │  PATCH /api/v1/agents/{id}      agents.py:62  (tenant-checked)
          ▼
  agents table row  ── single source of truth ──┐
          │                                       │ (+ businesses + service_catalog_items)
          ▼  _load_config()                       agent_config_service.py:76
  ONE prompt template: concierge.j2
          │
    ┌─────┴─────────────────────────────┐
    ▼                                    ▼
  render_system_prompt()            render_vapi_assistant()
  agent_config_service.py:114       agent_config_service.py:169
    │  (for_vapi=False)                  │  (calls render_system_prompt(for_vapi=True),
    ▼                                    ▼   then wraps it in the assistant JSON)
  Web chat: LangGraph builds a       Phone: assistant JSON is pushed to Vapi at
  fresh prompt EVERY turn            SAVE time via deploy_to_vapi (:672); Vapi then
  (graph.py:359)                     serves calls from its stored copy
```

Note the timing asymmetry: chat renders **lazily**, once per turn, so it always
reflects the current rows. Voice renders **eagerly**, at deploy, and Vapi keeps
that render until the next deploy overwrites it.

The dashboard also runs a **debounced sync**: after any settings save (services,
hours, profile, or the agent tab), the UI waits ~2 seconds for edits to settle,
then makes a single `POST /api/v1/agents/deploy` call — so a burst of edits
becomes one Vapi update instead of one per keystroke.

Two **preview endpoints** render exactly what will run, with no external calls —
handy for seeing the effect of a change:
[`GET /agents/preview/system-prompt`](../api/app/api/v1/agents.py#L202) and
`/preview/vapi-assistant`.

### One template, two render paths (not two prompts)

`_load_config` ([`:76`](../api/app/agents/config/agent_config_service.py#L76))
loads the business, the freshest `concierge` agent row, and the service catalog
in one shot; `render_system_prompt` ([`:114`](../api/app/agents/config/agent_config_service.py#L114))
resolves the tone block and hours text, then renders
`concierge.j2`. Voice calls the *same* method with `for_vapi=True` and wraps the
result. The only differences flow from one flag (`is_voice`/`for_vapi`):

| | Web chat (`for_vapi=False`) | Voice (`for_vapi=True`) |
|---|---|---|
| Date | `current_time_line()`, sent in its own message (see §4) | Not in the template; a Vapi Liquid `{{ "now" \| date }}` expression resolves per call so it never goes stale |
| Length | `max_tokens=1024` ([`graph.py:230`](../api/app/agents/graph.py#L230)) | `maxTokens: 300` ([`:577`](../api/app/agents/config/agent_config_service.py#L577)) for latency |
| Booking link | pasted into the chat | texted, after a verbatim SMS-consent line |
| If voice disabled | n/a | prompt replaced with a "paused" message and **zero tools** |
| Extra payload | none | full assistant spec: voice, Deepgram transcriber, tool JSON-schemas, metadata |

**Why one template:** the owner authors once and both channels agree on services,
prices, hours, booking mode, tone, and instructions — there's no second prompt to
drift out of sync. The flag only handles the genuine channel differences above.

### `concierge.j2` structure

The template ([`config/templates/concierge.j2`](../api/app/agents/config/templates/concierge.j2))
is one file with these sections, several of which branch on `booking_mode`:

identity → about the business → persona (the tone block) → services offered →
business hours → source priority (structured data beats the knowledge base) →
**intake** (uses `intake_instructions` if set, else a default whose time-step
branches on booking mode) → **tools available** (descriptions vary by booking
mode) → **style rules** (one question at a time, 1–3 sentences, never leak
internal terms like "lead"; large per-mode branches) → owner's additional
guidance appended verbatim.

### Deploy-to-Vapi mechanics

[`deploy_to_vapi`, `agent_config_service.py:672`](../api/app/agents/config/agent_config_service.py#L672):
1. Requires `settings.vapi_api_key`.
2. `SELECT business … FOR UPDATE` — a row lock that serializes concurrent deploys for the same business (so two saves can't race).
3. `render_vapi_assistant()` builds the JSON.
4. If no `vapi_assistant_id` is stored yet, list Vapi's assistants and adopt any already stamped with this `business_id` in metadata (prevents duplicates after drift).
5. `PATCH` the existing assistant if known, else `POST` a new one.
6. Store the returned id + timestamp in `business.settings_json` so future deploys patch.

---

## 2. Agent Runtime — LangGraph ReAct {#agent-runtime}

We use the prebuilt `create_react_agent` from `langgraph.prebuilt` — **not** a
custom `StateGraph`. "ReAct" = the loop *reason → act (call a tool) → observe
(read the result) → repeat*. Internally it wires a small graph:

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

- **`agent_node`** calls the LLM with the current message list. If the reply
  contains tool calls, control flows to `tools_node`; if not, the graph ends.
- **`tools_node`** runs the requested tools (in parallel if several), appends a
  `ToolMessage` per call, and loops back.

**Wiring** — [`graph.py:405`](../api/app/agents/graph.py#L405):
```python
mode = business_booking_mode(business)      # which tools this business gets
agent = create_react_agent(
    model=_build_llm(),                     # OpenAI gpt-4o by default; Claude if configured
    tools=get_tools(mode=mode),
    prompt=system_prompt,
)
lc_messages = _db_messages_to_langchain(prior_messages)   # replay full history
lc_messages.append(HumanMessage(content=user_message))
result = await agent.ainvoke({"messages": lc_messages})
```

**No LangGraph checkpointer.** State is reconstructed from Postgres every turn
(see §3), so there's no Redis or external checkpoint store to run in V1.

### How the agent decides *which* tool to call

We never parse text to guess intent — tool selection is native LLM function
calling, and LangGraph routes on a structured field:

1. **Bind + advertise.** `create_react_agent` calls `model.bind_tools(tools)`.
   Each `@tool` function's signature and docstring become a JSON-schema tool
   definition sent to the model every request. **The docstrings are the selection
   instructions** — e.g. `create_lead`'s docstring tells the model to call it once
   it has name, phone, and service.
2. **Model emits tool calls.** When it wants a tool it returns an `AIMessage` whose
   `.tool_calls` is a populated list of `{name, args, id}`; when done, an
   `AIMessage` with empty `.tool_calls` and plain text.
3. **LangGraph routes on that field** — non-empty `.tool_calls` → `tools_node`;
   empty → `__end__`. That boolean is the entire "which path" decision; no regex
   in our code.
4. **`tools_node` executes + appends** a `ToolMessage` (tagged with the matching
   `tool_call_id`) and loops back so the model sees the results.
5. **Repeat** until a tool-call-free reply; we read `result["messages"][-1]` and
   unwrap any Anthropic content-block list with
   [`_extract_text`, `graph.py:255`](../api/app/agents/graph.py#L255).

**LLM selection** — [`_build_llm`, `graph.py:218`](../api/app/agents/graph.py#L218):
```python
def _build_llm(model: str | None = None) -> BaseChatModel:
    model_name = model or settings.chat_model          # default keeps agent callers unchanged
    if _is_claude(model_name):                         # the model's name decides
        return ChatAnthropic(model=model_name, max_tokens=4096, effort=..., ...)
    return ChatOpenAI(model=model_name, temperature=0.5, max_tokens=1024)   # default
```
Controlled by `LLM_PROVIDER` (`openai` default). `CHAT_LLM_PROVIDER` overrides it
for web chat only; unset, web chat follows `LLM_PROVIDER`. The `model` argument exists so
non-agent callers can pick their own surface; the agent itself never passes it.

Claude gets different settings: no `temperature` (Claude 5 models reject it), low
effort on Haiku 5.5, more output room because its thinking counts toward the limit,
and cache marks on the fixed prompt, without which Claude gives no repeated-text
discount. All system messages must come before the chat; Claude rejects later ones.
A reply with no text becomes "could you say that again?" and is logged as
`agent.chat_turn_empty_reply`.

**Three model surfaces, not two.** Each resolves per provider and is tuned for a
different dominant pressure — mixing them is the smell that
[lessons.md L3](../tasks/lessons.md) warns about:

| Property | Surface | Optimizes for | Default (OpenAI / Anthropic) |
|---|---|---|---|
| `settings.chat_model` | LangGraph chat agent | Reasoning depth, tool routing; ~600ms is invisible to someone reading | `gpt-4o` / `claude-haiku-5-5` |
| `settings.voice_model` | Vapi voice assistants | First-token latency, felt on every turn of a call | `gpt-4o-mini` / `claude-haiku-4-5` |
| `settings.background_model` | Sentiment scoring (§3) | Cost per call — nobody is waiting, output is a few structured fields | `gpt-4o-mini` / `claude-haiku-4-5` |

`voice_model` and `background_model` hold the same value today, which is exactly
why they're separate settings: retuning voice to a premium low-latency model must
not silently raise the cost of scoring every conversation. `test_llm_provider.py`
asserts the two stay independent.

### How many agents run

| Agent type | Runs today? | Where |
|---|---|---|
| `concierge` | **Yes** — LangGraph ReAct per chat turn / Vapi per call | [`graph.py:341`](../api/app/agents/graph.py#L341) |
| `qualification`, `booking`, `followup` | No (V1.5) | `agents` table rows only |

See §9 for the multi-agent plan and its latency tradeoff.

---

## 3. Conversation State & Agent Memory {#conversation-state}

There is **no separate "memory store."** Memory *is* the Postgres conversation —
no Redis, no in-memory cache, no vector "memory" index, no checkpointer. Chat and
phone read/write the same tables. Memory lives in tiers:

| Tier | Column / Table | What's stored | When updated | Lifetime |
|---|---|---|---|---|
| **Working memory** (dialogue) | `messages` rows (FK → `conversations`) | Every customer ↔ AI turn as ordered, append-only rows | After each turn (chat); all at once at end-of-call (voice) | Lives with the conversation |
| **Scratch / slot memory** | `conversations.state_json` → `last_offered_slots`, `last_availability_intent` | The 2–3 slots actually offered to the customer, plus the day/time-of-day constraint behind them — full field lists below | When `get_availability` runs — written with an explicit flush, since the next turn's prompt depends on it | Overwritten each availability lookup |
| **Action memory** (web chat) | `conversations.state_json` → `completed_actions` | What the agent did earlier in this chat: tool name and the start of its result, newest 10. Lookups are left out. Without it the model sees only its own words and may deny what it did | End of each web chat turn that ran such a tool | Lives with the conversation |
| **Derived read** (not agent memory) | `conversations.state_json` → `sentiment` | How the *customer* felt: label, 0–100 score, one-line reason, timestamp | Lazily on `GET /conversations/{id}`, when missing or stale | Overwritten when a newer message arrives |
| **Prompt snapshot** | `conversations.system_prompt` | The exact prompt the model saw (audit/debug) | Start of each chat turn; from transcript at end-of-call | Last write wins |
| **Long-term / cross-conversation** | `leads.intake_json`, `leads.conversation_summary`, `customers` | Structured intake facts, a 2–4 sentence recap, and customer identity | When `create_lead` / `update_lead_intake` run, and at end-of-call | Persists across separate conversations |
| **Audit memory** | `tool_logs` rows | Every tool call: name, inputs, output, error | Every tool invocation | Append-only |

**State reconstruction per turn** —
[`_db_messages_to_langchain`, `graph.py:243`](../api/app/agents/graph.py#L243):
```python
def _db_messages_to_langchain(db_messages: list[Message]) -> list[BaseMessage]:
    for msg in db_messages:
        if msg.sender_type == "customer":
            result.append(HumanMessage(content=msg.body))
        elif msg.sender_type in ("ai", "owner"):
            result.append(AIMessage(content=msg.body))
    # tool/system messages live in tool_logs, not injected here
```

**Why `state_json` for slots?** Vapi dispatches each tool call as a separate HTTP
request — it doesn't replay prior tool results. When the caller says "I'll take
option 2", Vapi calls `create_booking` with no memory of what was offered. So
`get_availability` parks the offered slots in `state_json`, and
[`_build_conversation_state_prompt`, `graph.py:269`](../api/app/agents/graph.py#L269)
reads them back (slots at [`:319`](../api/app/agents/graph.py#L319)) and injects
them into the next turn's prompt, so "option 2" resolves to a concrete
`provider_id` + `start_time`.

**What's actually in `state_json`.** The main keys, written by unrelated
subsystems — which is the important thing to know before touching this column:

| Key | Written by | Merge discipline |
|---|---|---|
| `last_offered_slots` | `get_availability` | Overwritten wholesale each lookup |
| `last_availability_intent` | `get_availability` | Overwritten wholesale each lookup |
| `completed_actions` | `run_chat_turn` | Merged — re-reads the row under a lock, appends, reassigns |
| `sentiment` | `ensure_conversation_sentiment` (§3b) | Merged — reads the dict, sets its own key, reassigns |

⚠️ **Every writer must reassign the whole dict, never mutate in place.**
SQLAlchemy does not track in-place mutation of a JSONB dict, so a mutate-only
write is silently dropped — this is the [L17](../tasks/lessons.md) incident, and
it happened on this exact column. The pattern all three writers follow:

```python
state = dict(conversation.state_json or {})   # copy
state["<key>"] = …                            # set
conversation.state_json = state               # reassign — this is what marks it dirty
await db.flush()                              # explicit, don't wait for end-of-request
```

Now that two subsystems share the column, "overwritten wholesale" applies
**per key**, not to the object: `get_availability` replacing its two keys must
not drop `sentiment`, and vice versa. There's a regression test for exactly
that (`test_preserves_existing_state_json_keys`).

The two availability keys, in detail:

`last_offered_slots` — a list, one entry per slot shown, in display order
([`_save_last_offered_slots`, `booking_tools.py:312`](../api/app/agents/tools/booking_tools.py#L312)):

| Field | Example | Role |
|---|---|---|
| `label` | `"Wednesday May 13, 1:00 PM to 2:30 PM"` | Exactly what the customer saw. Built by [`Slot.label()`, `adapters/base.py:26`](../api/app/agents/adapters/base.py#L26) — the range separator is the word "to", not an en-dash, so TTS reads it naturally. Recover the day by splitting on the first `", "` |
| `service_name` | `"AC Repair"` | Canonical catalog name (`service.name`), the re-fetch key when the customer refines |
| `date_preference` | `"Wednesday afternoon"` | The raw phrase that produced this set |
| `provider` / `provider_id` | `"Carlos"` / UUID | `create_booking` argument — slots in one set may span different providers |
| `start_time` / `end_time` | ISO 8601, UTC offset | `create_booking` argument |
| `local_date`, `local_start_time`, `local_end_time` | `"2026-05-13"`, `"1:00 PM"`, `"2:30 PM"` | Business-local rendering, so the agent can talk about the slot without redoing timezone math |

```jsonc
// conversations.state_json → last_offered_slots
[
  {
    "label": "Wednesday May 13, 1:00 PM to 2:30 PM",
    "service_name": "AC Repair",
    "date_preference": "Wednesday afternoon",
    "provider": "Carlos",
    "provider_id": "33333333-3333-3333-3333-333333333334",
    "start_time": "2026-05-13T20:00:00+00:00",
    "end_time":   "2026-05-13T21:30:00+00:00",
    "local_date": "2026-05-13",
    "local_start_time": "1:00 PM",
    "local_end_time":   "2:30 PM"
  },
  {
    "label": "Wednesday May 13, 3:00 PM to 4:30 PM",
    "service_name": "AC Repair",
    "date_preference": "Wednesday afternoon",
    "provider": "Carlos",
    "provider_id": "33333333-3333-3333-3333-333333333334",
    "start_time": "2026-05-13T22:00:00+00:00",
    "end_time":   "2026-05-13T23:30:00+00:00",
    "local_date": "2026-05-13",
    "local_start_time": "3:00 PM",
    "local_end_time":   "4:30 PM"
  }
]
```

`last_availability_intent` — one object, the constraint *behind* that set
([`_save_last_availability_intent`, `booking_tools.py:266`](../api/app/agents/tools/booking_tools.py#L266)).
This is the cursor that makes a follow-up like "anything later?" mean *later than
what was already shown*:

| Field | Type | Values it can hold | Derived from |
|---|---|---|---|
| `service_name` | `str` | Canonical catalog name — `"AC Repair"` | `service.name` on the resolved catalog row |
| `date_preference` | `str` | The customer's raw phrase, unnormalized — `"tomorrow"`, `"Wednesday afternoon"`, `"around 2pm"`, `"latest Friday"` | The `date_preference` argument to `get_availability` |
| `date_start` / `date_end` | `str \| null` | ISO dates bounding the searched window — `"2026-05-13"`. Equal for a single day, spread for `"this week"`. **Null** when the phrase couldn't be parsed | [`_parse_date_preference`, `:491`](../api/app/agents/tools/booking_tools.py#L491) |
| `wants_latest_time` | `bool` | `true` for `"latest"`, `"last available"`, `"last slot"`, `"end of day"`, `"as late as possible"` | [`_is_latest_time_intent`, `:226`](../api/app/agents/tools/booking_tools.py#L226) |
| `wants_earliest_time` | `bool` | `true` for `"earliest"`, `"first available"`, `"first slot"`, `"start of day"`, `"as early as possible"` | [`_is_earliest_time_intent`, `:240`](../api/app/agents/tools/booking_tools.py#L240) |
| `local_start_time` | `str \| null` | ISO local time when the customer named a clock time — `"4pm"` → `"16:00:00"`, `"4:30 PM"` → `"16:30:00"`. Null otherwise | [`_exact_time_preference`, `:175`](../api/app/agents/tools/booking_tools.py#L175) |
| `local_start_hour` / `local_end_hour` | `int \| null` | Local-hour bounds for broad phrases: morning → `null, 12`; afternoon → `12, 17`; evening → `17, null`. Both null when no time-of-day word appears | [`_time_preference_bounds`, `:163`](../api/app/agents/tools/booking_tools.py#L163) |
| `relative_direction` | `str \| null` | `"before"` (earlier/before), `"after"` (later/after), `"near"` (around/close to/nearby), or null | [`_relative_time_direction`, `:254`](../api/app/agents/tools/booking_tools.py#L254) |

```jsonc
// conversations.state_json → last_availability_intent, after "anything Wednesday afternoon?"
{
  "service_name": "AC Repair",
  "date_preference": "Wednesday afternoon",
  "date_start": "2026-05-13",
  "date_end":   "2026-05-13",
  "wants_latest_time":   false,
  "wants_earliest_time": false,
  "local_start_time": null,     // customer named a band ("afternoon"), not a clock time
  "local_start_hour": 12,       // "afternoon" → 12:00–17:00 local
  "local_end_hour":   17,
  "relative_direction": null    // no earlier/later/around phrase in the request
}
```

**Clock time vs. band — two alternative capture paths.** Despite the similar
names, `local_start_time` and `local_start_hour`/`local_end_hour` record
different kinds of request, and in practice only one side is ever populated.
`local_start_time` means *the customer named a specific clock time*;
the hour bounds mean *the customer named a time-of-day band*:

| Customer says | `local_start_time` | `local_start_hour` / `local_end_hour` | `relative_direction` |
|---|---|---|---|
| `"Wednesday afternoon"` | `null` | `12` / `17` | `null` |
| `"tomorrow morning"` | `null` | `null` / `12` | `null` |
| `"this evening"` | `null` | `17` / `null` | `null` |
| `"how about 4pm?"` | `"16:00:00"` | `null` / `null` | `null` |
| `"Wednesday around 4pm"` | `"16:00:00"` | `null` / `null` | `"near"` |
| `"Wednesday"` | `null` | `null` / `null` | `null` |

`_exact_time_preference` only matches an explicit clock time (`4pm`, `4:30 PM`,
`10am`), so a phrase like "afternoon" leaves `local_start_time` null and falls
through to `_time_preference_bounds` instead.

**Why `_relative_time_direction` matches whole words.** It uses `\b`-anchored
regexes ([`:254`](../api/app/agents/tools/booking_tools.py#L254)) rather than
plain substring tests, because `"after"` is a substring of `"afternoon"`. With
substring matching, every afternoon request was tagged
`relative_direction: "after"`. That was inert on its own — the direction only
filters when there's an anchor clock time to compare against
([`:754`](../api/app/agents/tools/booking_tools.py#L754) →
[`:786`](../api/app/agents/tools/booking_tools.py#L786)), and "Wednesday
afternoon" supplies none — but *not* inert once an earlier turn had named a
time, because a truthy direction makes the current turn **inherit the previous
anchor** ([`:722`](../api/app/agents/tools/booking_tools.py#L722)):

> "Anything around 2pm?" → … → "What about Wednesday afternoon?"
> inherited `local_start_time = 14:00`, then kept only slots strictly *after*
> 2:00 PM and sorted by nearness to it — silently dropping the 12:00–2:00 PM
> slots the customer had just asked for.

Fixed 2026-07-26. The regression test is the **two-turn** sequence
(`test_get_availability_afternoon_does_not_inherit_earlier_anchor_time`); the
single-turn `test_get_availability_honors_afternoon_preference` passed
throughout, since the bug needed a prior intent to inherit from. Any new phrase
added to that helper must stay word-boundary safe.

⚠️ **`local_start_time` means two different things in `state_json`.** The same
key name appears in both objects, with a different type and a different purpose:

```jsonc
last_offered_slots[0].local_start_time    → "1:00 PM"    // display string of an offered slot's start
last_availability_intent.local_start_time → "16:00:00"   // ISO time the customer asked for
```

The first is `strftime("%-I:%M %p")` for the agent to read aloud
([`:353`](../api/app/agents/tools/booking_tools.py#L353)); the second is
`time.isoformat()`, used as a filter input
([`:303`](../api/app/agents/tools/booking_tools.py#L303)). Anything that walks
`state_json` generically — a dashboard renderer, a debug script — has to key off
which sibling object it's in, not off the field name.

`relative_direction == "near"` is what gates the deterministic around-a-time
reply at [`graph.py:191`](../api/app/agents/graph.py#L191) — an "around 2pm"
request is treated as a *refinement* even when 2pm was already offered, because
it means exact/before/after rather than "book the old 2pm slot."

**Two write paths, two shapes.** The full object above is written once slots
have been searched ([`:926`](../api/app/agents/tools/booking_tools.py#L926) when
none were found, or via `_save_last_offered_slots` at
[`:941`](../api/app/agents/tools/booking_tools.py#L941) when some were). There's
also an early write at
[`:663`](../api/app/agents/tools/booking_tools.py#L663) on the *unparseable date*
path, which sets only `service_name`, `date_preference`, and the hour bounds —
so `date_start`/`date_end` are null and the booleans false. Don't assume every
field is populated.

Both availability keys are exposed to the dashboard via
`ConversationWithMessages` ([`schemas/__init__.py:186`](../api/app/schemas/__init__.py#L186)),
so the shape is a de-facto API contract, not purely internal scratch. `sentiment`
is exposed separately and more deliberately — as a typed `sentiment` field on
`ConversationRead` (so it reaches the inbox *list* too), fed by a
`Conversation.sentiment` property that reads the blob out of `state_json`.

### 3b. Conversation sentiment {#conversation-sentiment}

**What and why.** `tool_logs` records what the agent did; sentiment records how
the customer *felt* — one question only. Owners can't read every transcript, so
each conversation gets a label, a 0–100 score, and one sentence naming the
moment that drove it — [`app/agents/sentiment.py`](../api/app/agents/sentiment.py).
The product rationale is in [ARCHITECTURE.md §11](ARCHITECTURE.md); this
section is the mechanics. **Whether a human needs to follow up is a separate
question, answered by escalation (§3c), not by a sentiment label** — see that
section for why they were split.

**Shape written into `state_json["sentiment"]`:**

```jsonc
{
  "label": "negative",          // positive | neutral | negative
  "score": 30,                  // 0-100; 0 = very negative, 50 = neutral
  "reason": "The customer was repeatedly asked for their name despite already providing their address.",
  "prompt_version": 2,          // which SENTIMENT_PROMPT_VERSION produced this read
  "updated_at": "2026-09-26T22:47:00.738143+00:00"   // ISO; drives the freshness gate
}
```

**Pipeline** — two functions, mirroring `summarize.py`'s split:

| Function | Job |
|---|---|
| `score_conversation_sentiment(db, conversation_id)` | Builds the transcript, makes one structured LLM call, returns a parsed model or `None`. **Never persists.** |
| `ensure_conversation_sentiment(db, conv, force=False)` | Decides *whether* to score (freshness), then writes + flushes. Errors swallowed. |

**Structured output.** This is the repo's first use of
`llm.with_structured_output(ConversationSentiment)` — a Pydantic model whose
`Field(description=...)` strings are sent to the model as its output schema, so
they're written as *instructions*, not as notes to us. The `score` field carries
`ge=0, le=100`, so an out-of-range hallucination fails validation rather than
reaching the database. A result that isn't a parsed model (some provider/parser
combinations degrade to a raw dict) is rejected and logged.

**Three guards worth knowing:**

1. **Customer must have spoken.** Every conversation opens with the AI's
   greeting, so a visitor who loaded the widget and left still has a non-empty
   transcript. Scoring those returned a plausible `neutral 50` for each one,
   which buried the conversations that actually went wrong — `_has_customer_message`
   short-circuits before the LLM call.
2. **Pin `updated_at` across the write.** Sentiment is a derived read, not
   customer activity, and the inbox is ordered by `updated_at` — so letting
   `TimestampMixin`'s `onupdate` fire would make *opening* a conversation jump
   it to the top of the owner's inbox. Pinning it also avoids the expired-column
   lazy load that 500s the response ([lessons.md L19](../tasks/lessons.md)).
   Note `conv.updated_at = prior` alone is not enough: assigning a column its
   existing value is no history change, so SQLAlchemy omits it from the UPDATE
   and the onupdate wins anyway. `flag_modified(conv, "updated_at")` is what
   forces it into the SET clause.
3. **`SENTIMENT_PROMPT_VERSION` gates the freshness check too.** A stored blob
   whose version doesn't match the current constant is treated as stale and
   rescored, same as a missing value — this is what retires labels from a
   retired prompt (notably the removed `frustrated` label below) without a
   data migration. Bump the constant only when the same transcript would now
   score differently — a wording tweak with the same meaning shouldn't trigger
   a full corpus rescore, and every bump is one billable LLM call per
   conversation.

**Freshness / when it runs.** Eagerly for phone, at `end-of-call-report`
([`vapi.py`](../api/app/api/v1/vapi.py), `force=True`, alongside the lead
summary) — deliberately **outside** the `if conv.lead_id:` block, since
sentiment is per-conversation while the summary is per-lead, and an
out-of-scope call that never created a lead still has a customer who felt
something. Lazily for chat, from `GET /conversations/{id}`
([`conversations.py`](../api/app/api/v1/conversations.py)): rescore when
`force=True`, when nothing is stored, when `prompt_version` doesn't match, or
when the newest `Message.created_at` is later than the stored `updated_at`.
Web chat has no terminal event (§10), so opening the thread is its only
reliable trigger.

The message-timestamp gate is also what handles **"customer books happily, then
sours"**: the post-booking turns are newer than the stored read, so the next
view rescores rather than showing the mid-conversation score. Note the tie
problem in BACKLOG (`created_at` is transaction time) makes this comparison
coarser than it looks, though it errs toward rescoring.

**A subtlety in the eager end-of-call path:** by the time sentiment scoring
runs, `vapi.py` has already set `conv.status = "closed"` and flushed the
transcript messages — that flush alone expires `conv.updated_at` (its
`onupdate=func.now()` is server-side, so SQLAlchemy can't know the new value
without a refetch), and `ensure_conversation_sentiment` reads `conv.updated_at`
synchronously to pin it (guard 2 above). Reading an expired attribute outside
an explicit `await` raises `MissingGreenlet` under asyncio. The fix is a
*targeted* refresh right before the call —
`await db.refresh(conv, attribute_names=["updated_at"])` — never a bare
`db.refresh(conv)`, which would also touch `Conversation.customer`
(`lazy="raise"`) and trade this crash for a different one. Same failure class
as guard 2 and [lessons.md L19](../tasks/lessons.md), hit one step earlier.

**Model surface.** Uses `settings.background_model`, separate from `chat_model`
and `voice_model` (§2) — nobody waits on this call, so it's tuned for cost.

**Backfill.** [`scripts/backfill_sentiment.py`](../api/scripts/backfill_sentiment.py)
walks existing conversations and scores them once; it reuses the same freshness
gate (so a `prompt_version` bump is what makes a re-run pick up everything
scored by a retired prompt), and `--dry-run` / `--limit` / `--business-id` keep
it controllable.

**Known limits** (all in [BACKLOG.md](BACKLOG.md)): it lives in `state_json`, so
it can't be filtered or aggregated; one score per conversation loses the arc.

### 3c. Conversation escalation {#conversation-escalation}

**What and why.** A separate question from sentiment: *does a human need to
call this customer back.* Where sentiment is inferred post-hoc from a
transcript, escalation is set **live**, by the agent's own tool call —
`handoff_to_human` in
[`messaging.py:27`](../api/app/agents/tools/messaging.py#L27) (§6 below has the
full tool writeup). Four columns on `conversations` (migration
`49b9087bedef`, 2026-09-26):

```jsonc
escalation_status:      "needs_review" | "handled" | null   // null = nothing needed
escalation_trigger:     "customer_requested" | "agent_judgment" | null
escalation_reason:      "Wants to dispute last month's invoice."  // free text; display only
escalation_handled_at:  "2026-09-26T23:32:23Z" | null
```

**Real columns, not `state_json`, unlike sentiment (§3b) — and that
difference is deliberate, not an inconsistency.** Escalation needed to be
filterable and countable from day one: the Inbox's "Needs human" badge and
filter are the entire point of the feature. Sentiment doesn't need that yet,
so it stayed in the cheaper, migration-free `state_json` path — see
[BACKLOG.md](BACKLOG.md) for the promotion plan once a feature (the Overview
KPI tile) actually needs to query on it.

**`trigger` is a closed enum for counting; `reason` is free text for reading.**
The tool's `reason` argument was already free text before this; `trigger` is
new, and maps directly onto the tool's own docstring bullets: "the customer
asks to speak to a person" → `customer_requested`; the other four (unresolved
complaint, past-work dispute, out of scope, agent uncertainty) →
`agent_judgment`. The Vapi tool schema in
[`agent_config_service.py`](../api/app/agents/config/agent_config_service.py)
carries the identical enum — a guarded pair of tests
([`test_handoff_instructions.py`](../api/tests/agents/test_handoff_instructions.py))
keep the two from drifting the way the wording once did.

**Re-escalation always reopens.** `handoff_to_human` unconditionally sets
`escalation_handled_at = None` whenever it fires, even if the conversation was
previously `handled` — a fresh escalation is a new problem, not a continuation
of a resolved one.

**Deliberately not a `conversations.status` value.** `status` is the
phone-session lifecycle field (`"open"` at creation, `"closed"` only at end of
call — §10/§11); a `status="escalated"` value would be overwritten by
`"closed"` seconds after the single most common case, a handoff at the end of
a phone call. Separate columns keep "call closed **and** needs human"
representable.

**The non-UUID conversation id.** On the Vapi tool-call path,
`current_conversation_id` (§5) falls back to the raw `call_id` string when
conversation resolution failed upstream (`vapi.py`) — not a parseable UUID.
`handoff_to_human` guards the `UUID(...)` parse and still writes its
`tool_logs` audit row either way, so a malformed conversation id degrades the
Inbox flag, never the audit trail.

**Known limit** (in [BACKLOG.md](BACKLOG.md)): only the live tool sets this.
A post-hoc reviewer pass — one more field on the existing sentiment call —
is queued to catch what the live agent misses (judged wrong over the whole
arc, the customer abandoned, or a promised follow-up that never called the
tool). It is also what would restore the signal the removed `frustrated`
sentiment label used to carry, this time as its own, honestly-separate field
rather than folded into sentiment.

### How far back the agent remembers

**Within one conversation: the entire history — no window, no truncation, no
rolling summary in V1.** Every chat turn rebuilds the full message list from the
first message and hands all of it to the model —
[`chat.py:118`](../api/app/api/v1/chat.py#L118):
```python
prior_result = await db.execute(
    select(Message)
    .where(Message.conversation_id == conversation.id)
    .order_by(Message.created_at)          # no LIMIT, no offset
)
```
So "how far back" = back to the first turn, every time. The ceiling is the model's
context window, not any app-level cutoff. A sliding window / recursive summary is
a V1.5 task for very long threads.

**Across conversations: selective, through the lead/customer records — not the raw
transcript.** A returning *phone* caller is matched by phone number plus a compatible name in
`create_lead` (`_find_or_create_customer`), reusing the existing `Customer`; durable facts live in `leads.intake_json` and the
2–4 sentence `leads.conversation_summary`. A brand-new conversation starts with an
empty message list and does **not** replay an old transcript.

### Web chat — what survives a reload / new tab / reboot

Server-side a conversation lives forever (just Postgres rows). Whether the *agent*
keeps remembering depends on whether the **browser still holds the
`conversation_id`**. In V1 the widget keeps it in **React in-memory state only** —
no `localStorage`, `sessionStorage`, or cookie (`web/app/app/widget/page.tsx`):

| Scenario | Remembers? | Why |
|---|---|---|
| Same tab, keep chatting | ✅ | `conversationId` stays in React state; server replays all prior messages |
| Close/reopen the widget bubble (same page) | ✅ | Open/close is just UI visibility |
| Refresh / reload | ❌ | React state wiped → id resets to `null` → next message creates a new conversation |
| **Clicking to another page on the host site** | ❌ | `widget.js:13-20` injects the iframe on *every* host page load, so the component remounts — same effect as a refresh. The most common trigger in the wild, and the least obvious |
| New tab / new window / reboot | ❌ | Separate JS context (or gone) — nothing shared |
| Back button | ⚠️ | Usually survives, if the browser's bfcache restores the page with its JS heap intact. Browser-dependent — don't rely on it |

Worth being blunt about the navigation row, since it's the one that bites a real
visitor: someone who opens the chat on a business's Home page, gives their name
and describes the problem, then clicks through to Services, is greeted from
scratch — the agent re-runs intake and the owner sees two unrelated conversations
from one person. Nothing errors, so it's invisible unless you read the
transcripts. Fixing it is **BACKLOG #20** (persist `conversationId` in
`sessionStorage` keyed by `businessId`); it's a widget change only — the server
already resumes any conversation whose id it's handed.

The old `messages` are never deleted, but the widget has no way to reconnect to a
dropped `conversation_id`, so that history is orphaned. Web chat has no phone
number to match on, so a returning web visitor is effectively anonymous — not
re-linked to their prior `Customer`/`Lead`. Persisting the id in `localStorage`
(and folding web into the identity layer) is the V1.5 fix — see BACKLOG.

### Chat vs. phone — where "live" memory sits during a conversation

| | Chat | Phone (Vapi) |
|---|---|---|
| Who holds working memory *during* it | Our DB — each `POST /chat/message` persists in, runs, persists out | **Vapi's runtime**, in-memory, for the call. Our server is called only when a *tool* fires ([`run_vapi_tool_call`, `graph.py:486`](../api/app/agents/graph.py#L486)) |
| When the transcript hits our DB | Immediately, turn by turn | **All at once at `end-of-call-report`** ([`vapi.py:400`](../api/app/api/v1/vapi.py#L400)) |
| Mid-call cross-tool memory | `state_json` + DB messages | `state_json` only (each Vapi tool call is a fresh request) |

So during a voice call our DB shows **zero `messages` until the call ends** — the
live memory is inside Vapi. That's why
[`ensure_lead_summary(..., force=True)`, `vapi.py:469`](../api/app/api/v1/vapi.py#L469)
runs in the end-of-call handler: it's the first moment the full transcript is
canonical on our side.

### Retention

- **`messages`, `tool_logs`, `leads`, `customers`:** kept for the life of the
  business record in Postgres. **There is no purge job** — the 7-day
  transcript-deletion policy in [ARCHITECTURE.md §11](ARCHITECTURE.md) is a stated
  commitment **not yet enforced by code**, so transcripts are currently retained
  indefinitely (dev and prod). See [OPERATIONS.md](OPERATIONS.md) for the full
  retention table.
- **Raw call audio:** never stored — text transcript only.

### Returning-customer continuity (V1.5)

Today a returning customer in a *new* conversation can't reschedule/cancel, because
those paths and the booking-state injection key off `conversation.lead_id`, which
is `null` on a fresh conversation. Agreed direction: make the **phone number** the
durable identity key across web and phone, look up the customer's open
lead + active booking, and link them onto the current conversation — gated by a
lightweight name-on-file check since phone-only lookup is weak auth. Full plan in
[BACKLOG.md](BACKLOG.md).

---

## 4. DB → System Prompt: how config becomes context {#db-to-system-prompt}

Two-layer pipeline, executed fresh on every chat turn:

```
PostgreSQL
  ├─ businesses (name, timezone, settings_json → address, description, hours, booking_mode)
  ├─ agents     (tone, instructions, intake_instructions, opening_message, use_knowledge)
  └─ service_catalog_items (name, duration_min, price_range_min/max)
          │
          ▼ _load_config()                    agent_config_service.py:76
          ▼ render_system_prompt()            agent_config_service.py:114
   • business name/timezone/vertical; settings_json → location, description
   • business hours → human-readable string (_hours_text)
   • tone → one of 3 _TONE_BLOCKS strings    agent_config_service.py:43
   • service catalog → name + price + duration
   • intake_instructions / instructions from the agent row
          │
          ▼ Jinja2 render                     templates/concierge.j2
     system_prompt (the same for the whole conversation)

     turn_context (changes between messages)
   • current_time_line(): the business's date and time
   • _build_conversation_state_prompt():
     - existing booking (if the lead has one) → prevents re-booking
     - last_offered_slots from state_json → agent can confirm a picked slot
          │
          ▼ sent to the model in this order   graph.py run_chat_turn
     system_prompt → tool descriptions → turn_context → earlier messages → newest message
          │
          ▼ both parts together, stored on the conversation
     conversations.system_prompt
```

**Why the changing part is sent separately.** Every model call re-sends the whole
prompt. OpenAI bills text it has just seen at half price, but only up to the first
difference. The time used to be the prompt's first line, so the first model call for
every customer message paid full price. The end of the *system prompt* isn't good
enough either, because the tool descriptions come after that. Measured 2026-12-13 on
the second message of a chat, plus how often the agent skipped the "is it happening
right now?" question on a gas smell:

| Where the time goes | Input at the lower price | Skipped the question |
|---|---|---|
| Start of the system prompt (before) | 0% | 20 of 60 |
| End of the system prompt | about 53% | 26 of 60 |
| Own system message, next to the newest message | about 95% | 45 of 60 |
| **Own system message, before the chat history (now)** | about 95% | 12 of 40 |

(The first two rows used the older, longer tool descriptions.)

So **never put anything that changes between messages in `concierge.j2` or a tool
description** (`tests/agents/test_chat_prompt_layout.py` checks the prompt), and treat
the order as part of the prompt: moving the same words changed what the agent did.
Each message's `agent.chat_turn_complete` log line has `model_calls`, `input_tokens`,
`cached_input_tokens` and `output_tokens`, so a drop in the discount shows up there.

**Only the last message of a turn reaches the customer.** Text the agent writes in the
same step as a tool call is dropped, which is right for filler ("let me check") but lost
emergency safety words. `_with_dropped_safety_words` puts those back, word for word from
the business's emergency rules.

**Tone blocks** — [`_TONE_BLOCKS`, `agent_config_service.py:43`](../api/app/agents/config/agent_config_service.py#L43):
`friendly_concise` (competent dispatcher, contractions, short — default) ·
`professional` (clear, minimal small talk) · `warm` (empathetic, conversational).

---

## 5. Tool Injection — the ContextVar pattern {#tool-injection}

LangGraph's `@tool` decorator requires **module-level** functions (not instance
methods), so they can't take a DB session as an argument. The fix is a Python
`ContextVar` — a per-async-task context (like thread-local storage, but for
asyncio), so concurrent requests never see each other's values.

**Definitions** — [`context.py:32`](../api/app/agents/context.py#L32):
```python
db_session:              ContextVar[AsyncSession] = ContextVar("agent_db_session")
current_business_id:     ContextVar[str]          = ContextVar("agent_business_id")
current_conversation_id: ContextVar[str]          = ContextVar("agent_conversation_id")
current_source:          ContextVar[str]          = ContextVar("agent_source", default="web_chat")
```

**Set/reset** around the agent run — [`graph.py:389`](../api/app/agents/graph.py#L389):
```python
token_db = db_session.set(db)
# ... business_id, conversation_id set too
try:
    result = await agent.ainvoke({"messages": lc_messages})
finally:
    db_session.reset(token_db)          # always clean up, even on error (graph.py:480)
```

Inside a tool: `db = db_session.get()`, `biz = UUID(current_business_id.get())`.
[`run_vapi_tool_call`, `graph.py:486`](../api/app/agents/graph.py#L486) uses the
same pattern, additionally setting `current_source` to `"vapi_inbound"` so tools
can tag `tool_logs` and `leads.source` with the channel.

### One session per turn — and why every tool body holds a lock

The ContextVar hands **the same** `AsyncSession` to every tool in a turn: one
session, one transaction, committed once by the endpoint. That is deliberate —
a lead and its booking must land together — but it collides with how the model
calls tools. When one assistant message contains several tool calls (a normal
`create_lead` + `get_availability` intake turn), LangGraph dispatches them
**concurrently** with `asyncio.gather`, and `AsyncSession` is not safe for
concurrent use.

Interleaved tool bodies fail in two ways. The loud one raises *"This session is
provisioning a new connection; concurrent operations are not permitted."* The
quiet one is a **lost write**: one coroutine's flush clears the unit-of-work
bookkeeping for an attribute the other just set, so the `UPDATE` never runs and
nothing raises. That is a real incident, not a hypothetical — it dropped
`conversations.state_json["last_offered_slots"]`, which blanked the next turn's
state prompt and its refinement safety net, and the agent told a customer a
wide-open day had nothing after 8:30 AM.

The guard is a per-turn lock, set alongside the other ContextVars
([`graph.py:392`](../api/app/agents/graph.py#L392)) and held for the whole tool
body by [`serialize_session`, `context.py:44`](../api/app/agents/context.py#L44):

```python
@tool
@serialize_session          # ← required on every tool that touches the session
async def get_availability(...): ...
```

**Rules for anyone adding a tool:**

1. Decorate it with `@serialize_session` under `@tool`. The tools are all
   DB-bound, so serializing them costs no meaningful latency.
2. Don't "solve" this by disabling parallel tool calls on the model — that is
   provider-specific, reverts silently on a model or library change, and leaves
   the session unsafe.
3. Write conversation state with an explicit `await db.flush()`. A write left
   pending until end-of-request is a write another coroutine can discard.
4. When no lock is set the decorator is a pass-through, which is what the Vapi
   webhook path wants: one tool per HTTP request, its own session.

A failure inside `write_tool_log()` is logged at **error** with the conversation
id ([`tool_logger.py:56`](../api/app/agents/tools/tool_logger.py#L56)) for the
same reason — the session is the only shared state a tool can corrupt, so a
logging failure means the tool's own writes are suspect.

---

## 6. The Tools {#tools}

**The toolset is chosen per business by booking mode**, not a fixed list —
[`get_tools(mode)`, `tools/__init__.py:12`](../api/app/agents/tools/__init__.py#L12):

```python
def get_tools(mode: str = "calendar") -> list:
    base = [search_knowledge, create_lead, update_lead_intake, update_customer_contact,
            handoff_to_human]
    if mode == "calendar":     return base + [get_availability, create_booking,
                                              reschedule_booking, cancel_booking]
    if mode == "booking_link": return base + [send_booking_link, update_lead_change_request]
    return base + [update_lead_change_request]          # none / preferred_time
```

Every tool wraps its logic in a `try/finally` that calls
[`write_tool_log()`, `tools/tool_logger.py:17`](../api/app/agents/tools/tool_logger.py#L17)
→ `tool_logs`, a durable audit trail of every invocation.

### `search_knowledge` — [`search_knowledge.py:42`](../api/app/agents/tools/search_knowledge.py#L42)
`query → embedding → cosine-distance search on knowledge_chunks → top-5 chunks →
joined text`. Falls back to returning any chunks if no embeddings exist yet.
Read-only. Included only when `agent.use_knowledge` is on.

### `create_lead` — [`lead_tools.py:52`](../api/app/agents/tools/lead_tools.py#L52)
Required: `customer_name`, `customer_phone`, `service_type`; optional `urgency`,
`address`, `preferred_time`.
```
1. Guard: if conversation.lead_id already set → return it (idempotent)
2. Customer lookup by phone (same business) → update name, or INSERT
3. ServiceCatalogItem lookup by ilike(service_type) → may be null
4. INSERT Lead(stage="new", source=current_source, intake_json={service_type,urgency,address,…})
5. UPDATE conversations SET lead_id, customer_id
6. write_tool_log(); return "Lead created. lead_id=<uuid>"
```

### `update_lead_intake` — [`lead_tools.py:529`](../api/app/agents/tools/lead_tools.py#L529)
Shallow-merges an **arbitrary, LLM-supplied** dict of intake details (e.g.
`{"furnace_age_years": 10, "symptom": "no heat"}`) into `leads.intake_json`, and
writes `conversation_summary` (+ its `_updated_at`). This is where `intake_json`
gets its dynamic, per-conversation keys — independent of any per-service
`intake_schema_json` (which is unused in V1; see ARCHITECTURE version table).

### `update_lead_change_request` — [`lead_tools.py:327`](../api/app/agents/tools/lead_tools.py#L327)
**Non-calendar modes only.** When a customer wants to reschedule/cancel but the
business isn't on the built-in calendar, the agent can't touch a real appointment —
so this **annotates the lead** for the owner. It writes flags onto the existing
lead's `intake_json` (or creates a new tagged `Customer`+`Lead` if none is linked):

| key in `leads.intake_json` | value |
|---|---|
| `change_request` **or** `cancellation_request` | `true` (per `request_type`) |
| `change_note` **or** `cancellation_note` | the customer's note |
| `preferred_time` | new desired time, customer's words (change only) |
| `requires_booking_followup` | `true` — **drives the dashboard badge** |

It does *not* create a booking or change `lead.stage`. **UI:** the leads list shows
an amber pill ("Change request" / "Cancel request" / "Needs booking") plus a
"Prefers: …" line ([`leads-table.tsx:169`](../web/app/app/leads/leads-table.tsx#L169));
the lead detail shows a follow-up banner + note ([`[id]/page.tsx:147`](../web/app/app/leads/[id]/page.tsx#L147)).
The agent never claims the change is done. *(Opaque name — rename queued in [BACKLOG.md](BACKLOG.md).)*

### `send_booking_link` — [`messaging.py:64`](../api/app/agents/tools/messaging.py#L64)
**`booking_link` mode only.** On phone, texts the owner's scheduling URL (with SMS
consent) via `app.services.sms.send_sms`; in chat, the URL is pasted from the
prompt instead. Records SMS consent. Opt-outs are enforced inside `send_sms`
against the `sms_opt_outs` ledger, which returns `status="opted_out"`; the tool
tells the agent to switch channel rather than offer to retry.

### `get_availability` — [`booking_tools.py:588`](../api/app/agents/tools/booking_tools.py#L588)
**`calendar` mode.** Inputs: `service_type`, `date_preference` (natural language).
```
1. Parse date_preference → (start, end) + time-of-day bounds + intent
   (earliest / latest / around a clock time / "anything later")
2. adapter.get_availability(AvailabilityRequest)   ← native.py:63
   • a named single day is enumerated in full (uncapped)
   • open-ended multi-day scans ("this week") stop at
     MAX_AVAILABILITY_SLOTS = 6  (booking_tools.py:19)
3. Deduplicate slots by time (multiple providers, same window → show once)
4. Pick the 2 (or 3, for around/close-to) shown:
   • narrowed requests — earliest / latest / around a time — take the head
     of the list, since it is already the answer to what was asked
   • everything else takes a spread across the soonest day
     (_spread_slots), so a wide-open day reads "8:00 AM or 12:30 PM"
     rather than "8:00 or 8:30"
5. Save the shown slots to conversations.state_json["last_offered_slots"]
6. Return "1. Thu May 15 10:00 AM | provider_id=X | start_time=…"
   + a coverage line (_coverage_note)
```
The template instructs the agent to copy `provider_id` and `start_time`
**exactly** into `create_booking` — no interpretation.

**The tool never claims the shown list is the whole day.** It used to: the
response was headed *"Only the slots listed below are currently bookable"*,
which was written as an anti-hallucination guard but doubled as a factual claim
about the calendar — so the model told a customer with 18 open times that a day
had only two. The two jobs are now separate sentences:

```
Only offer or book times this tool has returned — never invent a date or time.
  1. Monday July 27, 8:00 AM to 9:30 AM  | provider_id=… | start_time=…
  2. Monday July 27, 12:30 PM to 2:00 PM | provider_id=… | start_time=…
Showing 2 of 18 open times on Monday July 27 (8:00 AM to 4:30 PM). Do not
describe the day as full or as having only these times. …
```

The count is only emitted when the lookup was uncapped and every shown slot
falls on one local day; a capped multi-day scan says *"More times may be open on
{day} beyond those listed"* instead. `tool_logs.output_json.slots_offered_total`
records how many were really open, which is the ground truth when a customer
reports being told a day was full.

### `create_booking` — [`booking_tools.py:1010`](../api/app/agents/tools/booking_tools.py#L1010)
**`calendar` mode.** Inputs: `lead_id`, `provider_id`, `service_type`, `start_time`.
```
1. Extract/validate UUIDs (strip stray text); fall back to conversation.lead_id
2. ServiceCatalogItem → duration → end_time
3. Re-verify availability via adapter for that date (catches races)
4. adapter.create_booking() → _raise_if_overlap (gap buffer) → INSERT Booking
5. UPDATE leads SET stage="booked"; write_tool_log()
```
`reschedule_booking` ([`:1329`](../api/app/agents/tools/booking_tools.py#L1329)) and
`cancel_booking` ([`:1508`](../api/app/agents/tools/booking_tools.py#L1508)) are the
calendar-mode change paths.

### `handoff_to_human` — [`messaging.py:27`](../api/app/agents/tools/messaging.py#L27)
Takes `reason` (free text) and `trigger` (`customer_requested | agent_judgment`,
a closed enum). Writes the audit `tool_logs` row, then — best-effort, guarded
against a non-UUID `current_conversation_id` — sets
`conversations.escalation_status = "needs_review"` plus `trigger`/`reason`, so
it surfaces on the Inbox (§3c has the full mechanics). Returns a message for
the agent to deliver. **No actual call transfer in V1** — the agent just says
a human will follow up, and the Inbox badge is what makes that promise
reachable.

---

## 7. Availability Algorithm {#availability-algorithm}

**File:** [`adapters/booking/native.py`](../api/app/adapters/booking/native.py).
The Google adapter delegates availability to this same code (it does *not* read
Google free/busy in V1 — see ARCHITECTURE.md §7).

**Constants:** `appointment_gap_min` (per-business, default 0; padded on both sides
of every existing booking, via `business_appointment_gap_min()`) ·
`SLOT_INCREMENT_MIN = 30` ([`native.py:44`](../api/app/adapters/booking/native.py#L44)).

**Walkthrough** — [`get_availability`, `native.py:63`](../api/app/adapters/booking/native.py#L63):
```
1. Load providers (all, or one if provider_id given)
2. Load ProviderAvailability → { provider_id: { weekday: [(start,end)] } }
3. Load Bookings in range (status != "cancelled")
4. Build busy intervals PER PROVIDER:
     busy[provider_id] = [(booking.start - gap, booking.end + gap), …]
5. Walk each date × provider × availability window, stepping every 30 min:
     skip if: in the past, outside the requested range,
              or overlaps THIS provider's busy intervals
     else append Slot(provider_id, start→UTC, end→UTC)
6. Sort by (start_time, provider_id); tool layer dedupes + caps at 6
```

Two consequences documented in ARCHITECTURE.md §7: busy intervals are **keyed by
provider**, so one provider's booking never blocks another; and only *our*
bookings are considered, so a block placed directly on a connected Google calendar
is invisible here.

### Which provider gets picked when two are free

Every free provider produces its own `Slot` for the same time window. The customer
is only ever shown **one** option per time — `_dedupe_slots_by_time`
([`booking_tools.py:22`](../api/app/agents/tools/booking_tools.py#L22)) keeps the
first slot per `(start, end)` and drops the rest. So "which provider" is decided
entirely by **what order the list is in when dedupe runs**, and that differs by
path:

| Path | Sort applied before dedupe | Effective winner |
|---|---|---|
| Normal request ("Wednesday", "afternoon", "latest") | `(slot.start, slot.provider_name)` ([`:818`](../api/app/agents/tools/booking_tools.py#L818)) | **Alphabetically first provider name** — Carlos beats Mike, every time |
| Around-a-time ("around 2pm") | distance from the anchor only ([`:810`](../api/app/agents/tools/booking_tools.py#L810)) | **Whatever order Postgres returned the rows in** — `sorted` is stable, so ties keep input order |

The input order itself is unspecified: the provider query has no `ORDER BY`
([`agents/adapters/native.py:74`](../api/app/agents/adapters/native.py#L74)),
unlike the dashboard's provider list, which does sort by name
([`providers.py:27`](../api/app/api/v1/providers.py#L27)). Row order is usually
insertion order in practice, but Postgres makes no guarantee and it can change
after updates.

**Three things this means today:**

1. **There is no assignment policy.** Nobody chose "alphabetical" — it's a
   tiebreaker in a sort that exists to order *times*, and provider choice falls
   out of it. On the around-a-time path there's no tiebreaker at all.
2. **No load balancing.** The same provider wins every contested slot until they
   are fully booked; only then does the next one start appearing. Work piles onto
   one tech while another sits empty.
3. **Skills are ignored.** `providers.skills_json` is seeded and exposed in the
   API ([`schemas/__init__.py:263`](../api/app/schemas/__init__.py#L263)) but no
   code reads it for matching — the availability walk loads *all* providers for
   the business. Any provider can be booked for any service, qualified or not.

**What it should be.** The fix is to make assignment an explicit, ordered policy
rather than a byproduct of sorting:

- **Filter first** — drop providers whose `skills_json` doesn't cover the
  requested service. This is a correctness gate, not a preference, and should
  land before any balancing work.
- **Then rank deterministically**, with the rule stated in one place instead of
  implied by a sort key. Least-loaded-first (fewest booked minutes that day) is
  the obvious default for field service and directly fixes the pile-up;
  round-robin on booking count is a simpler approximation.
- **Then break remaining ties stably** — by `provider.id`, so the same request
  gives the same answer twice and the around-a-time path stops depending on row
  order.
- **Longer term**, the ranking is where travel time belongs: preferring the tech
  already working near that address is the real optimization for HVAC/plumbing,
  and it needs the same seam.

Tracked as BACKLOG #21. Note this is separate from *offering* multiple providers
— when the customer has no preference, dedupe means they never choose a tech, which
is the right V1 call for a "just book me someone" flow. When they **do** ask for a
specific person ("can I see Dr. Gu?"), the agent passes `provider_name` to
`get_availability`; `_resolve_requested_provider` matches it to one provider
(case-insensitive, honorifics like "Dr." stripped) and the adapter only walks that
provider, so dedupe can't hide them. No match, or more than one, returns a
clarifying message instead of slots. In calendar mode the prompt also lists the
bookable providers by name (`concierge.j2` → "Team members you can book with").

**Overlap check for `create_booking`** —
[`_raise_if_overlap`, `native.py:251`](../api/app/adapters/booking/native.py#L251):
the same gap buffer, but via a live DB query, so it catches bookings created since
`get_availability` ran and prevents double-booking under concurrency.

---

## 8. Data Flows {#data-flows}

### 8a. Web chat → lead → booking
```
[Browser widget]  POST /api/v1/chat/message  { business_id, conversation_id?, message }
    ▼  chat.py:68  chat_message()
    │  get-or-create Conversation(channel="chat")   (create at chat.py:95)
    │  load prior Message rows (chat.py:118); INSERT inbound Message (chat.py:130)
    ▼  graph.py:339  run_chat_turn()
    │  render_system_prompt() + _build_conversation_state_prompt() → final prompt
    │  set ContextVars; create_react_agent(llm, get_tools(mode), prompt)
    │  ainvoke({ messages: prior history + HumanMessage })
    │     ┌─ ReAct loop ───────────────────────────────────────────────┐
    │     │ create_lead → INSERT Customer+Lead                          │
    │     │ get_availability → slots saved to state_json                │
    │     │ create_booking → INSERT Booking; lead.stage="booked"        │
    │     │ final AIMessage (no tool calls)                             │
    │     └────────────────────────────────────────────────────────────┘
    ▼  chat.py:149  INSERT outbound Message
    ▼  [Browser]  { reply, conversation_id }
```

### 8b. Voice call (Vapi) → lead → booking
```
[Caller dials Vapi number]
    ▼  Vapi routes the number to its stored assistant (settings_json.vapi_assistant_id).
    │  No call to our API here — the prompt and tool schemas were pushed at deploy time.
    ▼  [Vapi hosts the live LLM conversation with the same model]
    │  Vapi → POST /vapi/webhook  { type: "tool-calls", toolCallList }
    ▼  vapi.py:259  _get_or_create_conversation(call_id, channel="phone") (vapi.py:163)
    │              for each call: run_vapi_tool_call(...)  (graph.py:479)
    ▼  Return { results: [{ toolCallId, result }] }
    │  Call ends:
    │  Vapi → POST /vapi/webhook  { type: "end-of-call-report", artifact.transcript }
    ▼  vapi.py:400  find Conversation by external_thread_id == call_id; status="closed"
    │              persist each transcript turn as a Message (vapi.py:438)
    │              ensure_lead_summary(force=True)  (vapi.py:469)
```

---

## 9. Multi-agent: today and the latency tradeoff {#agent-to-agent}

**V1: a single agent.** Only the concierge ReAct graph runs. The four `agents`
rows (`concierge`, `qualification`, `booking`, `followup`) represent *future*
specialization, not current routing. They don't call each other — they'd share
state through DB rows:

```
concierge agent ──► tool calls ──► PostgreSQL ◄── (future) followup job
                                        shared: leads, bookings, customers,
                                        conversations, tool_logs
```

**Should we split into specialized agents?** It's a genuine tradeoff:

- **Cost.** Every handoff to another agent is another model round-trip. On a live
  phone or chat turn, extra hops add **latency the customer feels** — the opposite
  of what a real-time receptionist needs.
- **When it's worth it.** Specialization pays off **off the critical path**. The
  natural first candidate is the **follow-up agent as a background job** (planned
  on the queue) — it reads `leads`/`followups` and sends nudges with no customer
  waiting on it, so it can be as deliberate as it likes. That's a real multi-agent
  showcase without hurting response time.
- **What to avoid.** Splitting the *live* concierge into qualification→booking
  sub-agents that hand off mid-conversation would multiply latency for little gain,
  since one ReAct agent with the right tools already handles the whole flow.

So the direction is: keep one agent on the live path; add specialized agents only
where they run in the background.

---

## 10. Vapi vs. Chat: same tools, different runtime {#vapi-vs-chat}

| Aspect | Web chat | Vapi voice |
|---|---|---|
| LLM host | Our server via LangGraph | Vapi's infrastructure |
| Tool execution | LangGraph `tools_node` (in `ainvoke`) | HTTP webhook per tool call |
| Message persistence | After each turn (`chat.py`) | Batch at `end-of-call-report` |
| Conversation creation | [`chat.py:95`](../api/app/api/v1/chat.py#L95) | [`vapi.py:163`](../api/app/api/v1/vapi.py#L163) |
| System prompt | Rendered fresh every turn; the live date is sent separately (§4) | Rendered per call/deploy + Liquid date |
| Max tokens | 1024 ([`graph.py:230`](../api/app/agents/graph.py#L230)) | 300 ([`:577`](../api/app/agents/config/agent_config_service.py#L577)) for latency |
| History | DB messages → LangChain objects each turn | Vapi holds it in-memory; transcript persisted at end |

The single tool implementation runs identically for both; the `current_source`
ContextVar (`web_chat` vs `vapi_inbound`) tags `tool_logs` and `leads.source`.

---

## 11. Vapi Webhook Flow {#vapi-webhook-flow}

**Endpoint:** [`POST /api/v1/vapi/webhook`, `vapi.py:190`](../api/app/api/v1/vapi.py#L190).
**Security:** shared-secret or HMAC-SHA256 signature via `X-Vapi-Signature`
([`_verify_vapi_signature`, `vapi.py:118`](../api/app/api/v1/vapi.py#L118)) — HMAC
means we recompute a SHA-256 hash of the body with a shared secret and compare, so
a forged request without the secret is rejected. Skipped in `ENV=dev`.

| `message.type` | Handler | Action |
|---|---|---|
| `assistant-request` | [`vapi.py:235`](../api/app/api/v1/vapi.py#L235) | Render & return assistant JSON inline — **implemented but not currently wired**, see below |
| `tool-calls` | [`vapi.py:259`](../api/app/api/v1/vapi.py#L259) | Execute each tool, return results |
| `end-of-call-report` | [`vapi.py:400`](../api/app/api/v1/vapi.py#L400) | Persist transcript, close conversation |
| `status-update` | [`vapi.py:511`](../api/app/api/v1/vapi.py#L511) | Update `conversation.status` |
| other | — | `{}` 200 OK |

**Two ways an assistant *can* reach Vapi — only one is live.** Both render from
the same config via `render_vapi_assistant`; they differ in where the rendered
dict goes.

1. **Deploy (the path actually in use).** `POST /agents/deploy` renders and
   HTTP-pushes the assistant to Vapi, which stores it and returns an id we keep
   in `settings_json.vapi_assistant_id`. A provisioned phone number is bound to
   that id ([`agents.py:167`](../api/app/api/v1/agents.py#L167)), so inbound calls
   are served entirely from Vapi's stored copy — our API is contacted only for
   `tool-calls` and the end-of-call report.
2. **On-the-fly (`assistant-request`) — implemented, not wired.** The handler
   would return a fresh assistant per call, but nothing triggers it today:
   - the deployed assistant subscribes to only four server messages —
     `end-of-call-report`, `status-update`, `hang`, `tool-calls`
     ([`agent_config_service.py:608`](../api/app/agents/config/agent_config_service.py#L608))
     — `assistant-request` is not among them;
   - numbers from `provision-phone` are statically bound to an `assistantId`, so
     Vapi has no reason to ask;
   - [`vapi-setup.md`](vapi-setup.md) has the API key created with **Transient
     Assistant: OFF**, which is the capability this path depends on.

   It stays reachable only for a number hand-configured in the Vapi dashboard to
   point at a server URL.

⚠️ **So deploy-on-save is the only thing keeping voice current.** There is no
per-call re-render to fall back on. If the debounced `POST /agents/deploy` fails
(Vapi 5xx, expired key, network), the `PATCH` that saved the settings has already
succeeded independently — the owner sees the change applied while the phone keeps
running the previous prompt, tools, and booking mode until a later deploy
succeeds. Check the "Last synced" timestamp in Settings
([`settings-tabs.tsx:2157`](../web/app/app/settings/settings-tabs.tsx#L2157));
the booking-mode revalidation in `run_vapi_tool_call`
([`graph.py:532`](../api/app/agents/graph.py#L532)) is the server-side backstop
for the same drift.

---

## 12. Data Model — full field notes {#data-model}

Every business-scoped table has a `business_id` FK + index (tenant isolation). All
tables inherit `id` (UUID PK) + `created_at`/`updated_at`. Enum-like columns are
plain strings; their allowed values are listed below.

```
Business
 ├── settings_json: { hours, booking_mode(none|preferred_time|booking_link|calendar),
 │                    appointment_gap_min, video_meeting_enabled, booking_link_url,
 │                    address, description, vapi_assistant_id, vapi_phone_number(E.164)… }
 ├── Users            role: owner | staff; platform_admin: bool
 ├── Agents           type: concierge | qualification | booking | followup (one per type)
 │                    tone, instructions, intake_instructions, opening_message,
 │                    use_knowledge, voice_agent_enabled
 ├── ServiceCatalogItems  duration_min, price_range_min/max, intake_schema_json (unused V1)
 ├── Providers            calendar_external_id (per-provider GCal — unused V1)
 │    └── ProviderAvailability  weekday 0=Mon..6=Sun, start_time, end_time, exceptions_json
 ├── Customers           matched by phone (E.164) + compatible name; preferences_json (sms_consent), external_ids_json
 ├── SmsOptOuts          (phone, from_number) STOP ledger; not business-scoped — keyed on the
 │                       number pair carriers enforce on, so it outlives duplicate Customer rows
 ├── Conversations       channel: chat | phone | sms;  status: open (→ closed at end-of-call)
 │    ├── external_thread_id   Vapi call_id for phone; how end-of-call matches the convo
 │    ├── system_prompt        snapshot of the rendered prompt (audit/debug)
 │    ├── state_json           { last_offered_slots, last_availability_intent, sentiment } — the only mutable JSON;
 │    │                         two writers (booking tools + sentiment), so merge per key, never overwrite the object
 │    ├── escalation_status    null | needs_review | handled — real column, NOT state_json (§3c);
 │    │                         set live by handoff_to_human, cleared by an owner via PATCH
 │    ├── escalation_trigger   customer_requested | agent_judgment
 │    ├── escalation_reason, escalation_handled_at
 │    ├── lead_id, customer_id  FKs
 │    ├── captured_name        name given with no phone (no Customer possible — deduped by phone);
 │    │                         display-only fallback for customer_name, a linked Customer wins
 │    └── Messages       direction: in | out;  sender_type: customer | ai | owner;
 │                        tool_calls_json (raw LLM tool blocks, for debug — not re-executed)
 ├── Leads              stage: new | booked | quoted | completed | lost;  source: web_chat | phone | sms
 │    ├── intake_json         fixed keys (service_type, urgency, address) + booking-flow
 │    │                        flags + LLM-supplied ad-hoc keys (see §6)
 │    ├── conversation_summary (+ _updated_at)   2–4 sentence recap
 │    ├── score               int, nullable — UNUSED (no scoring logic in V1)
 │    └── Bookings      status: scheduled | completed | cancelled | no_show
 │         ├── external_system: native | google_calendar
 │         ├── sync_status: pending | synced | error; sync_error_reason; meeting_url
 │         └── start_time / end_time (timestamptz)
 ├── KnowledgeSources   source_type: pdf | url | text;
 │    │                  status: pending | indexing | indexed | failed | crawling;
 │    │                  crawl_mode: exact | path | domain
 │    └── KnowledgeChunks  content, embedding vector(1536), metadata_json
 ├── Integrations       provider: google_calendar; access/refresh_token, token_expiry,
 │                       calendar_id, push_config_json {channel_id, resource_id, expiry_ms, last_sync_at}
 └── ToolLogs           tool_name, input_json, output_json, error — append-only audit
```

**Field call-outs the diagram can't fully show:**
- `conversations.external_thread_id` — for phone, the Vapi `call_id`. Set when the
  conversation is created on the first tool-call, and matched again at
  `end-of-call-report` to attach the transcript.
- `conversations.state_json` — the one column that's mutated in place;
  everything else is append-only. Holds `last_offered_slots` and
  `last_availability_intent` (mid-conversation scratch, written by the booking
  tools) plus `sentiment` (a derived read, written after the fact — §3b). Two
  independent writers, so every write merges per key and reassigns the dict.
- `leads.intake_json` — a fixed core (`service_type`, `urgency`, `address`) plus
  booking-flow flags (`preferred_time`, `requires_booking_followup`,
  `change_request`/`cancellation_request`) plus free-form keys the model adds via
  `update_lead_intake`. Not validated against `service_catalog_items.intake_schema_json`.
- `service_catalog_items.intake_schema_json` — seeded `{"questions":[…]}` but read
  by nothing in V1 (the hook for dynamic per-service intake).
- `leads.score` — a real column, settable via API and seeded for demos, shown in
  the UI, but never computed or used for ranking (placeholder). **Not** related to
  conversation sentiment (§3b), which is conversation-scoped and lives in
  `state_json`: this one would rank *how promising a lead is*, that one measures
  *how a conversation went*.
- `providers.calendar_external_id` — per-provider Google calendar id; unused (see
  the calendar-scope decision in ARCHITECTURE.md §6).

**Design decisions:** `Booking.external_system="native"` distinguishes our rows
from Google/Housecall bookings · `Lead.stage: new → booked` is the V1 conversion
metric · `ToolLog` is append-only, never updated or deleted.

---

## 13. Key File Index {#file-index}

| What | File:line |
|---|---|
| `run_chat_turn` entry point | [`graph.py:341`](../api/app/agents/graph.py#L341) |
| `create_react_agent` wiring | [`graph.py:405`](../api/app/agents/graph.py#L405) |
| `run_vapi_tool_call` entry point | [`graph.py:486`](../api/app/agents/graph.py#L486) |
| `_build_llm` (LLM selection) | [`graph.py:218`](../api/app/agents/graph.py#L218) |
| DB messages → LangChain replay | [`graph.py:243`](../api/app/agents/graph.py#L243) |
| Conversation-state prompt builder | [`graph.py:269`](../api/app/agents/graph.py#L269) |
| Full-history reload (chat) | [`chat.py:118`](../api/app/api/v1/chat.py#L118) |
| Voice transcript persisted at end-of-call | [`vapi.py:400`](../api/app/api/v1/vapi.py#L400) |
| Lead summary generator | [`summarize.py:133`](../api/app/agents/summarize.py#L133) |
| Shared transcript builder (summary + sentiment) | [`summarize.py:43`](../api/app/agents/summarize.py#L43) |
| Sentiment scorer / freshness gate | [`sentiment.py`](../api/app/agents/sentiment.py) |
| Sentiment backfill script | [`scripts/backfill_sentiment.py`](../api/scripts/backfill_sentiment.py) |
| Sentiment badge styling + label meanings (UI) | [`web/app/lib/sentiment.ts`](../web/app/lib/sentiment.ts) |
| Escalation columns migration | [`49b9087bedef_add_conversation_escalation_fields.py`](../api/alembic/versions/20260926_2253_49b9087bedef_add_conversation_escalation_fields.py) |
| Escalation Inbox filter + badge (UI) | [`web/app/app/inbox/page.tsx`](../web/app/app/inbox/page.tsx) |
| "Mark handled" server action (UI) | [`web/app/app/inbox/[id]/page.tsx`](../web/app/app/inbox/%5Bid%5D/page.tsx) |
| ContextVar definitions | [`context.py:32`](../api/app/agents/context.py#L32) |
| `get_tools(mode)` toolset | [`tools/__init__.py:12`](../api/app/agents/tools/__init__.py#L12) |
| `create_lead` | [`lead_tools.py:52`](../api/app/agents/tools/lead_tools.py#L52) |
| `update_lead_intake` | [`lead_tools.py:529`](../api/app/agents/tools/lead_tools.py#L529) |
| `update_lead_change_request` | [`lead_tools.py:327`](../api/app/agents/tools/lead_tools.py#L327) |
| `get_availability` (tool) | [`booking_tools.py:588`](../api/app/agents/tools/booking_tools.py#L588) |
| `create_booking` (tool) | [`booking_tools.py:1010`](../api/app/agents/tools/booking_tools.py#L1010) |
| `handoff_to_human` / `send_booking_link` | [`messaging.py:27`](../api/app/agents/tools/messaging.py#L27) / [`:64`](../api/app/agents/tools/messaging.py#L64) |
| `search_knowledge` | [`search_knowledge.py:42`](../api/app/agents/tools/search_knowledge.py#L42) |
| Tool logger (audit) | [`tool_logger.py:17`](../api/app/agents/tools/tool_logger.py#L17) |
| `AgentConfigService` | [`agent_config_service.py:73`](../api/app/agents/config/agent_config_service.py#L73) |
| `render_system_prompt` / `render_vapi_assistant` | [`:114`](../api/app/agents/config/agent_config_service.py#L114) / [`:169`](../api/app/agents/config/agent_config_service.py#L169) |
| `deploy_to_vapi` | [`agent_config_service.py:672`](../api/app/agents/config/agent_config_service.py#L672) |
| Tone blocks | [`agent_config_service.py:43`](../api/app/agents/config/agent_config_service.py#L43) |
| Concierge template | [`concierge.j2`](../api/app/agents/config/templates/concierge.j2) |
| Default agents (seed) | [`seed.py:205`](../api/scripts/seed.py#L205) |
| `NativeCalendarAdapter.get_availability` | [`native.py:63`](../api/app/adapters/booking/native.py#L63) |
| `create_booking` (adapter) / `_raise_if_overlap` | [`native.py:175`](../api/app/adapters/booking/native.py#L175) / [`:251`](../api/app/adapters/booking/native.py#L251) |
| Vapi webhook handler | [`vapi.py:190`](../api/app/api/v1/vapi.py#L190) |
| `_get_or_create_conversation` | [`vapi.py:163`](../api/app/api/v1/vapi.py#L163) |
| `chat_config` / `chat_message` | [`chat.py:50`](../api/app/api/v1/chat.py#L50) / [`:68`](../api/app/api/v1/chat.py#L68) |
| All DB models | [`models/__init__.py`](../api/app/models/__init__.py) |
