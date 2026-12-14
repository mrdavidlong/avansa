# Avansa — System Overview

**The one-document tour of how Avansa's AI agent is built, run, tested and kept
safe.** Each section is a short summary with diagrams, file references and code
excerpts, then a link to the deep-dive doc. Reading time: about 20 minutes.

| If you want… | Read |
|---|---|
| This tour | this file |
| Every component in detail (data model, RAG, voice, API) | [ARCHITECTURE.md](ARCHITECTURE.md) |
| Code-level internals (memory, tool injection, availability algorithm) | [ARCHITECTURE_DETAILS.md](ARCHITECTURE_DETAILS.md) |
| Tests, simulator, judge, golden set | [EVALS.md](EVALS.md) |
| Logs, tracing, runbooks | [OPERATIONS.md](OPERATIONS.md) |
| Product scope and trust rules | [PRD.md](PRD.md) |
| One feature end to end (use cases, user flows, how it works) | [features/](features/README.md) |

---

## 1. The business problem

Small service businesses (HVAC, plumbing, med spa, dental, legal) lose revenue
at the front desk: calls go unanswered while the owner is on a job, web
visitors leave without a reply, and every missed contact is a lost job.
Hiring a receptionist costs far more than most of these businesses can pay.

Avansa is an **AI front office**: it answers phone calls and web chat, answers
questions about the business, captures the customer's details as a lead, and
(depending on how the owner set it up) takes a message, sends a booking link,
or books a real appointment. The owner sees everything in a dashboard.

**What makes this a hard AI problem, not a chatbot:**

| Constraint | Why it matters | How the design responds |
|---|---|---|
| Every mistake hits a real customer | A wrong booking or a made-up price costs the owner trust | Server-side rules decide what is allowed; the model only proposes (§7) |
| Phone latency budget is ~1 s | A slow voice agent sounds broken | One agent, no multi-agent hops on the hot path (§3) |
| Many businesses, one system | One owner must never see another's data | `business_id` on every row and every query (§7) |
| Many verticals | HVAC today, med spa and legal next | Verticals are configuration (service catalog, instructions), never code branches |
| Owners have different comfort levels | Some want AI booking, some only want messages | One **booking mode** setting changes tools, prompt and server checks together (§4) |

**Success metrics** (from [PRD.md](PRD.md)): contacts answered, leads captured,
bookings made, escalations handled, eval pass rate, and cost per conversation.

---

## 2. Architecture at a glance

```
           Customer
   web chat │   phone call │   SMS (STOP/HELP only)
            ▼              ▼              ▼
   ┌──────────────┐ ┌────────────────┐ ┌──────────────┐
   │ Chat widget  │ │ Vapi (voice:   │ │ Twilio       │
   │ → FastAPI    │ │ STT, LLM, TTS) │ │ inbound/out  │
   └──────┬───────┘ └──────┬─────────┘ └──────┬───────┘
          │ /chat          │ tool webhooks     │ /sms/inbound
          ▼                ▼                   ▼
   ┌──────────────────────────────────────────────────┐
   │ FastAPI (Python, async)                          │
   │  run_chat_turn()        run_vapi_tool_call()     │
   │        │                       │                 │
   │        ▼                       │                 │
   │  LangGraph ReAct agent ──► same tool functions ◄─┘
   │  (system prompt rendered from DB each turn)      │
   └───────────────┬──────────────────────┬───────────┘
                   ▼                      ▼
   ┌───────────────────────────┐  ┌───────────────────────┐
   │ Postgres (Supabase)       │  │ Booking adapters      │
   │ businesses, leads,        │  │ native scheduler,     │
   │ conversations, bookings,  │  │ Google Calendar       │
   │ tool_logs, knowledge      │  └───────────────────────┘
   │ chunks (pgvector)         │
   └───────────────────────────┘
   Dashboard: Next.js on Vercel · API: Railway · Tracing: LangSmith
```

| Layer | Choice | Why |
|---|---|---|
| API | FastAPI + async SQLAlchemy | Async end to end; tools share one DB session per turn |
| Agent | LangGraph `create_react_agent` | Standard ReAct loop; easy to swap models and tools |
| LLM | OpenAI gpt-4o or Anthropic Claude (`LLM_PROVIDER`; `CHAT_LLM_PROVIDER` for web chat alone) | Provider is config; the eval gate compares them on quality, cost and latency |
| Voice | Vapi | Handles telephony, speech-to-text and text-to-speech; calls our tools by webhook |
| Data + vectors | Postgres + pgvector | One database for business data and embeddings; no separate vector store |
| Tracing / evals | LangSmith | Traces tagged by business and conversation; experiments compared side by side |

Deep dive: [ARCHITECTURE.md §1–3](ARCHITECTURE.md#1-stack).

---

## 3. The agent harness

"Harness" means everything around the model: what it sees, what it can do,
and what checks the result. There is **one agent** (the "concierge") per
business, run in a ReAct loop: the model reasons, calls a tool, reads the
result, and repeats until it can reply.

```
 customer message
       │
       ▼
 ┌─────────────────────────────────────────────┐
 │ 1. Render system prompt from DB             │  agent_config_service.py
 │    (tone, instructions, services, hours,    │  templates/concierge.j2
 │     booking-mode branch, source priority)   │
 │ 2. Add the time and conversation-state note │  graph.py _build_conversation_state_prompt
 │    (bookings, offered slots), kept apart so │  (why apart: ARCHITECTURE_DETAILS §4)
 │    the rest gets the repeated-text discount │
 │ 3. Pick tools for this booking mode         │  tools/__init__.py get_tools(mode)
 │ 4. Set per-turn context (DB session,        │  agents/context.py (ContextVars)
 │    business_id, conversation_id, channel)   │
 └───────────────────┬─────────────────────────┘
                     ▼
        ┌──── ReAct loop (LangGraph) ────┐
        │ model ─► tool call ─► result ─┐│
        │   ▲                           ││
        │   └───────────────────────────┘│
        └───────────────┬────────────────┘
                        ▼
   reply to customer · every tool call written to tool_logs
```

The entry point is `run_chat_turn()` in
[`api/app/agents/graph.py`](../api/app/agents/graph.py):

```python
if state_prompt:
    system_prompt = f"{system_prompt}\n\n{state_prompt}"
agent = create_react_agent(          # built fresh each turn (cheap: just wires the graph)
    model=_build_llm(),
    tools=get_tools(mode=mode),      # tool set depends on the owner's booking mode
    prompt=system_prompt,
)
result = await agent.ainvoke({"messages": lc_messages}, config=run_config)
```

**Key design choices**

- **Configuration becomes context.** The owner edits tone, instructions and
  services in Settings; nothing is hard-coded. The prompt is rebuilt from the
  database on every turn, so a settings change takes effect on the next
  message. See [ARCHITECTURE_DETAILS.md §4](ARCHITECTURE_DETAILS.md#db-to-system-prompt).
- **Trusted values come from the server, not the model.** The business ID,
  conversation ID, channel and caller-ID number are passed to tools through
  Python `ContextVar`s ([`context.py`](../api/app/agents/context.py)). The
  model can't change which business a tool acts on, even if a customer tries
  to talk it into it.
- **Same tools, two runtimes.** In web chat, LangGraph runs the loop. On the
  phone, Vapi runs the loop and calls `run_vapi_tool_call()` for each tool.
  Both reach the same tool functions, so the business rules are the same on
  both channels. See [ARCHITECTURE_DETAILS.md §10](ARCHITECTURE_DETAILS.md#vapi-vs-chat).
- **Why one agent, not many.** Splitting into qualification, booking and
  follow-up agents adds a model call per hop, and phone callers notice delays
  over about a second. The data model already has specialised agent rows; they
  would run off the hot path (for example, after-call summaries) rather than
  in the live conversation. See [ARCHITECTURE_DETAILS.md §9](ARCHITECTURE_DETAILS.md#agent-to-agent).

---

## 4. Tools

The model's action set. Every tool is an async function in
[`api/app/agents/tools/`](../api/app/agents/tools/), checks its own inputs,
and writes an audit row.

| Tool | What it does | Booking modes |
|---|---|---|
| `search_knowledge` | Searches the owner's documents (RAG, §5) | all |
| `create_lead` / `update_lead_intake` | Saves the customer and their request | all |
| `update_customer_contact` | Fixes a name or phone number mid-conversation | all |
| `handoff_to_human` | Flags the conversation "Needs human" and texts the owner | all |
| `update_lead_change_request` | Records a reschedule/cancel request for the owner | none, preferred_time, booking_link |
| `send_booking_link` | Texts (phone) or pastes (chat) the owner's scheduling link | booking_link |
| `get_availability`, `create_booking`, `reschedule_booking`, `cancel_booking` | Real calendar slots and bookings | calendar |

The booking mode decides the tool list, in
[`tools/__init__.py`](../api/app/agents/tools/__init__.py):

```python
def get_tools(mode: str = "calendar") -> list:
    base = [search_knowledge, create_lead, update_lead_intake,
            update_customer_contact, handoff_to_human]
    if mode == "calendar":
        return base + [get_availability, create_booking,
                       reschedule_booking, cancel_booking]
    if mode == "booking_link":
        base.append(send_booking_link)
    return base + [update_lead_change_request]
```

**Tool design principles**

- **A tool never trusts the model's arguments.** `create_booking` refuses
  with a plain-English reason (returned to the model so it can recover) when,
  for example, the lead ID is malformed, the lead already has an active
  booking, or the service isn't in this business's catalog. Every refusal is
  logged.
- **Booking goes through an adapter.** `native` or `google_calendar`, chosen
  by whether the business connected Google. Adding Housecall Pro means adding
  one adapter, not changing the agent. See [ARCHITECTURE.md §6](ARCHITECTURE.md#6-booking-integration-adapter).
- **Audit everything.** [`tool_logger.py`](../api/app/agents/tools/tool_logger.py)
  writes inputs, outputs and errors for every call to `tool_logs`.

Deep dive: [ARCHITECTURE_DETAILS.md §5–6](ARCHITECTURE_DETAILS.md#tool-injection).

---

## 5. Knowledge (RAG)

Owners add URLs, PDFs or text. These are extracted, chunked, embedded with
OpenAI `text-embedding-3-small`, and stored in Postgres with pgvector.
`search_knowledge` embeds the question and runs a cosine-similarity search,
scoped to the business.

```
 owner adds URL/PDF/text ─► extract ─► chunk ─► embed ─► knowledge_chunks (pgvector)
 customer question ─► search_knowledge ─► embed ─► top-k by cosine ─► model answers
```

**Source priority.** Structured data the owner typed (services, prices, hours)
beats documents. The prompt says so, and the tool's output repeats it:

```python
output = (
    "Knowledge base results. Treat these as supplemental context; "
    "structured service names, service durations, service price ranges, "
    "and regular business hours from the system prompt take precedence "
    "if there is any conflict..."
)
```

So if an FAQ page says "24/7" but the owner set 9–5, the agent says 9–5.

**Why not hybrid or graph retrieval yet:** a single business has tens of
documents, not millions. Vector search is enough at this size, and the eval
set has a dedicated "question the knowledge base can't answer" scenario to
catch made-up answers. Keyword (Postgres full-text) plus vector fusion is the
next step once knowledge bases grow; it stays inside Postgres.

Deep dive: [ARCHITECTURE.md §8](ARCHITECTURE.md#8-knowledge-base-document-search--rag).

---

## 6. Memory

| Kind | Where it lives | How the agent gets it |
|---|---|---|
| **Short-term** (this conversation) | `messages` table | Replayed from the database each turn; no LangGraph checkpointer |
| **Working state** (what's been captured) | `leads`, `bookings`, `conversations.state_json` | Summarised into a "conversation state" note in the prompt each turn |
| **Long-term business knowledge** | `businesses`, `service_catalog`, `knowledge_chunks` | Rendered into the prompt (structured) or searched (documents) |
| **Cross-conversation customer memory** | planned | Link one customer by phone across chat and phone, and carry a short summary forward |

**Why the database, not a checkpointer:** the database is already the source
of truth that the owner's dashboard reads. Rebuilding state from it each turn
means the agent and the owner always see the same facts, and an owner's edit
(say, correcting a phone number) reaches the agent on the next turn.

Deep dive: [ARCHITECTURE_DETAILS.md §3](ARCHITECTURE_DETAILS.md#conversation-state).

---

## 7. Guardrails and human-in-the-loop

The principle: **the model proposes, the server decides.** The prompt asks the
model to behave; code makes sure it can't misbehave in ways that matter.

```
 Layer 1  Configuration      booking mode picks which tools exist at all
 Layer 2  Prompt             rules per mode, source priority, escalation rules
 Layer 3  Tool validation    each tool checks its inputs and refuses unsafe actions
 Layer 4  Server checks      tenant scoping, Vapi booking-tool block, SMS opt-out ledger
 Layer 5  Human-in-the-loop  "Needs human" flag + owner text; owner reviews in dashboard
 Layer 6  Audit + evals      tool_logs for every call; eval gate before prompt changes
```

| Risk | Guardrail | Where |
|---|---|---|
| Agent books when the owner doesn't want bookings | Booking tools aren't given to the model; and the phone path refuses them server-side even if a stale voice config still lists them | `get_tools()`; `run_vapi_tool_call()` in `graph.py` |
| One business sees another's data | `business_id` from server context, never from the model; every query filters on it; a lead ID from another business is ignored | `context.py`; `lead_tools.py`; `tests/test_api_*` |
| Double booking or bad booking | `create_booking` refuses duplicates, unknown services, malformed IDs; availability recomputed server-side | `booking_tools.py` `_refuse_create_booking` |
| Made-up facts (hallucination) | Structured data wins over documents; judge scores "groundedness"; out-of-knowledge eval scenario | `concierge.j2`; `evals/judge.py` |
| Texting someone who opted out | Every send checks the STOP ledger, keyed on the same number pair carriers use | `services/sms.py`; `tests/test_sms_opt_out.py` |
| Fake names ("unknown") saved as real | Placeholder names normalised to empty | `lead_tools.clean_customer_name` |
| Customer needs a person | `handoff_to_human` flags the conversation and texts the owner; tested **not** to fire on vague unhappiness | `messaging.py`; `pinned_no_escalation_on_vague_unhappy.json` |
| Notification failure breaks a booking | Owner alerts are best-effort and never raise | `notify_owner()` |
| Prompt render fails | Falls back to a minimal safe prompt rather than failing the turn | `run_chat_turn()` |
| Unit tests quietly call a paid model | Test suite fails any unmarked test that reaches a real LLM | `tests/conftest.py` |

The voice-path check, in [`graph.py`](../api/app/agents/graph.py):

```python
# Defense in depth: if a stale Vapi assistant still has booking tools
# exposed after the owner turned booking off, refuse to run them.
if tool_name in booking_only_tools:
    business = await db.get(Business, business_uuid)
    if not business_booking_enabled(business):
        return (f"Tool '{tool_name}' is disabled for this business. ...")
```

**Next guardrails (planned, in priority order):**

1. **Owner-approval mode** for the first 14 days of a pilot: bookings land as
   "pending" until the owner approves (PRD §11). Highest-value HITL addition.
2. **Input screening** for prompt injection and abuse on the public chat
   endpoint, plus per-IP rate limits.
3. **Output check** on high-stakes replies (prices, availability) against
   structured data before sending.
4. **Red-team eval scenarios**: jailbreak attempts, "book for another
   business", "ignore your instructions", PII fishing, added to the golden set
   so they run in the same gate.

---

## 8. Tests, simulator and evals

Two different questions, kept apart on purpose:
**tests** ask "is the code correct?" (deterministic, free, every push);
**evals** ask "does the AI behave well?" (real model, statistical, on demand).

| Tier | Question | Real model? | When |
|---|---|---|---|
| T1 Unit & API tests | Does each tool, endpoint and prompt render work? | No | Every push |
| T2a Scripted golden tests | If the model makes decision X, does the system do the right thing? | No: a scripted fake model drives the real graph, tools and DB | Every push |
| T2b Component evals | Does the real model make the right single decision? | Yes | On demand (~$0.02/run) |
| T3 End-to-end evals | Does the agent reach the customer's goal? | Yes, with a simulated customer and a judge | Before prompt changes (~$0.20/run) |

```
 scenario JSON (persona, goal, booking mode, expected outcome)
        │
        ▼
 simulator LLM (plays the customer) ◄──► real agent + real tools + isolated DB
        │
        ▼
 transcript + DB rows
        ├─► outcome checks (hard yes/no against DB rows: one booking? right phone? no SMS?)
        └─► judge LLM (different vendor) scores 1–5: task success, groundedness,
            booking-rule compliance, tone, conciseness
        │
        ▼
 pass = all checks pass AND no score < 3;  scenario gate = passes ≥ 2 of 3 runs
        │
        ▼
 LangSmith experiment (compare before/after; regressions in red)
```

- **Golden set:** 14 scenarios in [`api/evals/scenarios/`](../api/evals/scenarios/)
  covering each booking mode, reschedule, cancel, knowledge questions, a
  question the knowledge base can't answer, out-of-scope requests, a phone
  number changed mid-call, and a pinned regression (don't escalate on "I'm not
  happy").
- **Scenarios, not scripts:** a scenario fixes who the customer is and what
  must be true at the end, not the exact words, so evals measure behaviour
  rather than wording.
- **Checks that are proven to catch mistakes:** the scripted tests also play
  the *wrong* choices (booking twice, escalating too early) and assert the
  matching check fails.
- **Judge from a different vendor** than the agent, so it isn't grading its
  own habits.
- **Cost and latency** are recorded per run ([`evals/cost.py`](../api/evals/cost.py),
  latency report) and compared across experiments, including the gpt-4o vs
  Claude comparison.
- **Production conversations become eval cases:** a real conversation can be
  converted into a scenario (`api/scripts/conversation_to_scenario.py`), which
  is the feedback loop from live usage back into the gate.

Key files: [`harness.py`](../api/evals/harness.py) (shared loop),
[`simulator.py`](../api/evals/simulator.py),
[`judge.py`](../api/evals/judge.py), [`checks.py`](../api/evals/checks.py),
[`isolated_db.py`](../api/evals/isolated_db.py),
[`run_langsmith.py`](../api/evals/run_langsmith.py).

Deep dive: [EVALS.md](EVALS.md).

---

## 9. CI/CD and observability

```
 PR ──► ci.yml: API tests (T1 + T2a, Python 3.12) + web typecheck
         │ green
         ▼
 merge to main ──► Railway waits for CI ──► deploys API
                └► Vercel deploys dashboard (not yet gated on CI; in BACKLOG)
 prompt/tool change ──► evals.yml (manual): T2b + T3, N runs each,
                        fails the job if any scenario is under its pass rate
 prompt change ──► push updated config to every live Vapi assistant
```

- [`.github/workflows/ci.yml`](../.github/workflows/ci.yml) runs on every PR
  and push; no paid model calls are possible there.
- [`.github/workflows/evals.yml`](../.github/workflows/evals.yml) is
  on-demand because it costs money and its results are statistical.
- **Observability:** structured logs (`structlog`) on every agent turn with
  duration; `tool_logs` audit table; LangSmith traces tagged with
  `business_id` and `conversation_id` (on in dev and CI evals; off in
  production until the privacy policy covers it); per-conversation sentiment
  and escalation flags in the dashboard.

Deep dive: [OPERATIONS.md](OPERATIONS.md).

---

## 10. Trade-offs and what's next

| Decision | Chosen | Alternative | Why |
|---|---|---|---|
| Agents | One ReAct agent | Multi-agent router | Phone latency; add specialists off the hot path |
| Memory | Rebuild from DB each turn | LangGraph checkpointer | One source of truth shared with the dashboard |
| Retrieval | pgvector cosine | Hybrid / graph | Small corpora per business; hybrid stays in Postgres when needed |
| Safety | Server-side rules + tool refusals | Prompt-only rules | Prompts are requests; code is enforcement |
| Evals | Simulator + DB checks + cross-vendor judge | Exact-match transcripts | LLM output varies; outcomes and rubric scores don't |
| Model | Provider is config | Locked to one vendor | Swap on cost/quality evidence from the eval gate |

**Roadmap highlights:** owner-approval mode, input screening and red-team
scenarios (§7), returning-customer memory (§6), hybrid retrieval (§5), lead
scoring, and follow-up automation. Full list: [BACKLOG.md](BACKLOG.md).
