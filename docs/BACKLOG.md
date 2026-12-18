# Backlog (prioritized)

This is the single prioritized to-do list. Coarse "shipped vs planned" status
lives in `docs/ARCHITECTURE.md` → "Version status at a glance"; feature
definitions live in `docs/PRD.md`.

## Next up — Group A: agent capability, quality & observability

The highest-leverage AI-agent work — these deepen the core product *and* are the
strongest demonstrations of agent engineering (evaluation, observability, memory,
config-driven authoring, RAG, orchestration).

1. ~~**Enable LangSmith tracing (observability).**~~ — **SHIPPED 2026-09-27.**
   `LANGCHAIN_TRACING_V2` / `LANGCHAIN_API_KEY` / `LANGCHAIN_PROJECT` set via
   `.env.example` (dev) and the evals workflow (CI). **Not in prod**: see #9.
   Both `agent.ainvoke(...)` call sites
   in `api/app/agents/graph.py` (`run_chat_turn` and the Vapi tool-call path in
   `run_vapi_tool_call`) pass `config={"metadata": {"business_id",
   "conversation_id"}, "run_name": ...}` so traces filter by tenant. Covered by
   `api/tests/agents/test_langsmith_trace_metadata.py`. Rationale + Langfuse
   fallback in `docs/ARCHITECTURE.md` §11.
2. ~~**Agent golden-conversation set + eval harness (quality).**~~ — **SHIPPED
   2026-09-30** as the tiered harness in `api/evals/` (scripted golden tests in
   CI, live component + end-to-end evals on demand via `.github/workflows/evals.yml`,
   results in LangSmith). Plain-language guide: `docs/EVALS.md`. Findings it
   produced are tracked below under "Found by the eval harness". Original
   scope, kept for reference: No conversation-
   level tests or quality evals exist today (only deterministic tool/prompt tests).
   Build in order: (a) `api/tests/golden/` fixtures of representative multi-turn
   scripts (happy-path booking, reschedule, cancel, out-of-scope→handoff,
   `booking_link` mode, `none` mode, knowledge question), each asserting the
   expected tool sequence + outcome via `run_chat_turn` — deterministic `FakeAgent`
   in CI plus a key-gated real-model nightly run; (b) LLM-as-judge scoring
   (tone/accuracy/rule-following) tracked in Braintrust or Phoenix; (c) outcome
   metrics (booking-completion, handoff rate) from `tool_logs`. Detail in
   `docs/OPERATIONS.md` §4.
3. **Dynamic intake from `intake_schema_json` (config-driven authoring).** Make the
   agent ask *per-service* intake questions driven by each service's
   `service_catalog_items.intake_schema_json` (seeded today but read by nothing).
   Full design — the label/key/type model, question-first-with-auto-key UX, how it
   merges with the agent-level `intake_instructions`, and a GoHighLevel comparison —
   is in `docs/design-dynamic-intake.md`. **Not a small change (~3–6 days,
   high-blast-radius on the core prompt); do NOT attempt right before a demo.** The
   design doc has the effort/risk breakdown and a safe additive rollout.
4. **Tool-use viewer (UI + API) (observability).** Small build (~1–2 days), high
   value for debugging and demos since `tool_logs` already holds everything. API: a
   business-scoped `GET /tool-logs` (paginate; filter by conversation + tool_name).
   UI: a dashboard page listing recent tool calls (name, time, inputs, output,
   error), linkable from a conversation.
   ⚠️ **Correction (2026-07-28): this DOES need a data-model change.** `ToolLog`
   has no `conversation_id` column
   ([`models/__init__.py:549`](../api/app/models/__init__.py#L549)) — it stores
   only `business_id`, `tool_name`, `input_json`, `output_json`, `error`.
   `tool_logger.py:60` mentions a conversation id but only inside the *failure*
   log line; the persisted row never gets one. So "filter by conversation" and
   "linkable from a conversation" are both impossible today, and this entry's
   old "No data-model change" claim was wrong. Add a nullable
   `conversation_id` FK + index (the value is already available in the
   `current_conversation_id` ContextVar at write time) before starting the
   viewer. Found while trying to confirm whether `handoff_to_human` had fired
   for one conversation — currently only answerable by matching timestamps by
   hand.
5. **Long-thread memory management (context management).** Today every turn replays
   the *entire* message history (`chat.py:118` → `graph.py:241`) — fine for short
   chats, but unbounded for long ones. Add a sliding window + recursive
   summarization: keep the last N turns verbatim and fold older turns into a running
   summary injected into the prompt. Demonstrates context-window management, a core
   agent concern. See `docs/ARCHITECTURE_DETAILS.md` §3.
6. **Returning-customer cross-session memory (identity + memory).** Phone number as
   the durable identity key across web and phone; link a returning customer's open
   lead + active booking onto the new conversation so reschedule/cancel work across
   sessions (gated by a name-on-file check). Hybrid memory: full replay within a
   session, summary + lead/booking state across sessions. Full plan in the
   "Returning-customer continuity" entry below and `docs/ARCHITECTURE_DETAILS.md` §3.
7. **RAG quality upgrades (retrieval depth).** Today retrieval is top-5 cosine with
   no reranking or confidence gate. Add (a) a reranking step and/or hybrid
   (keyword + vector) search, and (b) a confidence threshold so low-similarity hits
   trigger a clarifying question instead of a guess (the trust/fallback stance in
   PRD §11). Touch points: `search_knowledge.py`, `knowledge_ingestion.py`.
8. **Multi-agent background follow-up agent (orchestration).** Build the parked
   follow-up pipeline as a *background* agent (off the live conversation path, so no
   latency cost) that reads `leads`/`followups` and drafts/sends nudges. The clean
   showcase of multi-agent done right — see `docs/ARCHITECTURE_DETAILS.md` §9 and
   the parked patch `docs/parked/sms_followups_pipeline.patch`.
9. **Turn on LangSmith tracing in prod (observability).** Decided
   2026-10-22 to wait: do it when a pilot needs real calls and chats
   debugged step by step. It's off now because the privacy policy doesn't
   cover it (why: `docs/ARCHITECTURE.md` §11). About 45 minutes plus
   David's review. Steps:
   1. **Privacy policy PR, held for David's review.** `privacy.html` is on
      the "must not change" list in `tasks/home-page.md` (Google sign-in
      verification, Twilio toll-free verification), so check that first.
      Draft wording:
      - §4, new bullet: "Monitoring and debugging: LangSmith (LangChain),
        which records the steps our AI takes in a conversation so we can
        find and fix errors."
      - §7, new line: "Debugging traces — deleted by our monitoring
        provider after 14 days."
      - §5: either say Google Calendar data may appear in debugging traces
        and is deleted after 14 days, or keep calendar data out of traces
        (LangSmith can hide chosen inputs and outputs) and leave §5 as is.
        Hiding it is the safer choice for Google's verification.
      - While editing §4, also add Twilio (SMS). It's already used and
        missing from the list.
      - Bump "Last updated".
   2. **Key.** David creates a personal access token
      `avansa-frontoffice-prod (Railway)` in LangSmith (Workspace 1, never
      expires) and saves it in Apple Passwords.
   3. **Railway** (service `avansa`): `LANGCHAIN_TRACING_V2=true`,
      `LANGCHAIN_PROJECT=avansa-prod`, and `LANGCHAIN_API_KEY` (David
      pastes the key). Deploy.
   4. **Check:** one web chat on a demo business shows a `chat_turn` in
      `avansa-prod`. Make sure no online evaluator or automation rule
      extends prod traces to 180 days.
   5. **Docs:** flip the prod rows in `docs/OPERATIONS.md` §4,
      `docs/PRODUCTION_SETUP.md` and `docs/ARCHITECTURE.md` (line 56 table
      and §11), and add the prod key to §11's key list.
   - Free plan: 5,000 traces a month, one seat. Watch usage once pilots
     are live.

### Conversation sentiment — follow-ups

Sentiment scoring shipped 2026-07-28 in a deliberately minimal form
(`api/app/agents/sentiment.py`): scored lazily on `GET /conversations/{id}`,
cached in `conversations.state_json["sentiment"]`, displayed on the conversation
detail page only. These are the deferred pieces, roughly in priority order.
(Left unnumbered on purpose — `docs/ARCHITECTURE_DETAILS.md` cites BACKLOG #20
and #21 by number, so the existing numbering can't shift.)

- **Promote sentiment out of `state_json` into real columns.** Prerequisite for
  *any* filtering, sorting, or aggregation — a JSONB key can't be indexed
  usefully for "show me this week's negative conversations." Add
  `sentiment`, `sentiment_score`, `sentiment_reason`, `sentiment_updated_at` to
  `conversations` plus an index on the label. The `state_json` blob was chosen
  to avoid a migration on a deadline, and is display-only by design. Escalation
  (`escalation_status` et al., 2026-09-26) took the column-promotion path
  already, since it needed to be filterable from day one — sentiment doesn't
  yet, so it stayed in `state_json` deliberately. Do this alongside the
  Overview KPI tile below, its actual reason to exist: promoting the columns
  with no consuming feature is plumbing with no payoff.
- **Sentiment trajectory** (`improving | stable | declining`) as a fourth field
  in the same structured call — near-zero marginal cost, since the model already
  reads the whole transcript in one pass. Distinguishes "rough start, ended
  happy" from "booked, then soured"; those can land on the same final score and
  are opposite situations. Booked-but-declining is the commercially interesting
  one: a cancellation and a bad review waiting to happen. Observed in the wild
  during the build — the model spontaneously wrote *"...satisfied after being
  booked, despite initial frustration with the interaction"*, i.e. it already
  perceives the arc and we're discarding it.
- **Real-time sentiment for web chat.** Phone is covered as of 2026-09-26:
  `ensure_conversation_sentiment(..., force=True)` runs eagerly in the Vapi
  end-of-call webhook (`api/app/api/v1/vapi.py`), outside the `if conv.lead_id:`
  block so an out-of-scope call still gets scored. Chat still has no terminal
  event, so its score only refreshes when an owner opens the thread — the
  Inbox *list* can show a stale or absent badge for chat specifically, which is
  backwards from "spot the unhappy customer at a glance." Recompute in a
  FastAPI `BackgroundTask` after each chat turn; copy `_run_ingest` in
  `api/app/api/v1/knowledge.py:273`, which opens its own `AsyncSessionLocal`
  because the request session is already closed by then.
- **~~Inbox "Processing…" has no time bound~~ — FIXED 2026-10-01.**
  `isEndOfCallProcessingPending` (`web/app/app/inbox/page.tsx`) was just
  `channel === "phone" && status === "closed"`, so any closed phone call with
  no sentiment read as "Processing…" forever: every call from before eager
  end-of-call scoring shipped (2026-09-27, `544f411`) that nobody had opened,
  and any call whose end-of-call scoring failed (the webhook logs
  `vapi.end_of_call.sentiment_error` / `score_conversation_sentiment.llm_error`
  and doesn't retry). Found on PNW Golf (lead `f01f3ec4…`, a 2026-09-15 call).
  Fix: the label now only shows within `END_OF_CALL_PROCESSING_WINDOW_MS`
  (5 min) of the conversation's `updated_at`, then falls back to "—". Prod was
  backfilled the same day with `scripts/backfill_sentiment.py` (all businesses:
  118 scored, 0 failed). The only ones left unscored are hang-ups with no
  customer turn, which by design never get a score. Still open: a
  failed end-of-call score isn't retried. It now shows "—" and gets scored
  when the owner opens it, but nothing re-scores it in the background.
- **Overview KPI tile** — avg sentiment / negative-conversation count this week.
  Needs the column promotion first.
- **Stamp scores with a prompt version, and re-score when it changes — SHIPPED
  2026-09-26.** `SENTIMENT_PROMPT_VERSION` in `api/app/agents/sentiment.py`
  (currently `2`, bumped for the `frustrated`-label removal below); the
  freshness gate rescores lazily on a mismatch, and a pre-versioning blob (no
  key at all) always counts as a mismatch. This is exactly the mechanism that
  retired the 2026-07-28 half-rescored corpus described below, this time
  without needing to hand-pick which conversations to redo.
- **The `reason` can be confidently wrong.** In the case that prompted the
  prompt rewrite, the model wrote *"did not receive immediate assistance or
  resolution"* about a conversation where the agent replied immediately — a
  fluent, plausible, false sentence shown to the owner as fact. The label was
  fixable by prompt; this failure mode isn't, and it argues for keeping `reason`
  strictly display-only (never aggregated, never used to drive automation).
  Any future eval harness for this feature should score reason-accuracy
  alongside label-accuracy for exactly this reason.
- **Fold sentiment into the summarize call.** Both run at the same moments over
  the same transcript. Merging them halves post-conversation LLM cost, but
  couples sentiment to the booking and end-of-call write paths — only worth
  doing once `with_structured_output` has proven itself in production.
- **Post-hoc reviewer pass — catch escalations the live agent never fired.**
  2026-09-26 shipped only the *live* signal: `handoff_to_human` sets
  `escalation_status` mid-conversation, decided turn-by-turn with only what's
  happened so far. A second pass over the finished transcript — one more
  field on the existing sentiment call, at near-zero marginal LLM cost since
  the transcript is already being read — would catch what the live agent
  misses:
  1. **The agent judged wrong over the whole arc.** No single turn looked
     escalation-worthy, but the transcript as a whole clearly is (the customer
     repeated their address three times and the agent kept asking). This is
     the class the removed `frustrated` sentiment label used to catch —
     collapsing sentiment to three labels removed the only signal for "the
     agent mishandled this and never admitted it," and this reviewer is what
     would restore it.
  2. **The customer abandoned** — hung up or closed the chat mid-intake,
     before the agent had a turn in which to decide.
  3. **The anti-escalation guardrail fired correctly and the conversation
     still died.** `handoff_to_human`'s docstring deliberately tells the agent
     not to escalate on vague unhappiness — ask what's wrong first. Customer
     never says, conversation ends. Correct live behavior, still wants a
     callback.
  4. **The agent promised follow-up in prose but never called the tool.** It
     tells the customer "a team member will follow up" with no
     `escalation_status` written — a trust-P0 gap (PRD §11) only a transcript
     read catches.

  The cost is timing, not tokens: phone gets this eagerly at end-of-call
  (alongside sentiment), but web chat has no terminal event, so it inherits
  the same staleness as "Real-time sentiment for web chat" above. A reviewer
  hit must never downgrade a live `needs_review`/`handled` state that
  `handoff_to_human` or an owner already set — it should only ever raise a
  `None` conversation to `needs_review`, with its own trigger value (e.g.
  `reviewer_inferred`) so the Inbox can still tell a live handoff from a
  caught one.
- **The agent-tuning dimension — attribute an AI shortfall and suggest a fix.**
  A third, later axis beyond sentiment (how did the customer feel) and
  escalation (does someone need to call them back): *did the AI itself
  underperform, and whose prompt needs tuning* — Avansa's system prompt
  (`concierge.j2`) or the business's own custom instructions
  (`agents.instructions` / `agents.intake_instructions`,
  `api/app/models/__init__.py:510-514`, edited at Settings → AI Receptionist,
  rendered at `concierge.j2:144-148`). In some cases a conversation is
  negative, needs human follow-up, *and* both prompts need a look — this is
  the round-2 work the user (2026-09-26) explicitly asked to defer:
  1. **Round 1 (this item): classify, don't suggest.** Emit a structured,
     countable category per conversation (not free text) — e.g. "misread the
     service catalog," "ignored an explicit instruction," "hallucinated a
     policy," "looped on already-given information" — plus an attribution of
     *whose* prompt is implicated, split the same way blame is split above:
     `avansa` (the shared `concierge.j2`) vs `business` (this business's own
     custom instructions). A business only ever sees its own attribution, with
     a nudge toward Settings → AI Receptionist; platform-attributed gaps are
     stored and queryable but have no dashboard surface yet (no admin role
     exists), so they're read via script/query until one does.
  2. **Round 2 (deferred): cluster, then suggest.** Root-cause analysis and a
     drafted prompt fix, but only after clustering across many conversations,
     never from one. "The `reason` can be confidently wrong" above documents
     the model producing a fluent, plausible, false sentence about a
     conversation it had just read in full — a single-conversation "suggested
     fix" pointed at a live system prompt inherits that exact failure mode,
     and clustering is the mitigation, not an optional refinement.

  Concrete build plan, merged with the post-hoc reviewer above: #35.

### ~~`test_api_chat.py` makes real LLM calls~~ — FIXED 2026-09-30

`run_chat_turn` is stubbed (autouse) and a conftest guard fails any real
provider call in unit tests unless marked `live_llm`; CI runs the file again.


**Confirmed 2026-07-28.** `api/tests/test_api_chat.py` contains no
`monkeypatch` / `patch` / `mock` of any kind — it POSTs to
`/api/v1/chat/message`, which runs the full LangGraph agent. With `api/.env`
present (the normal dev setup) every run hits the real provider: billable,
network-dependent, and non-deterministic, so a provider hiccup or a model
change fails the suite for reasons unrelated to the code under test. It also
means `make test` quietly costs money.

Fix: stub `run_chat_turn` at the module level the way `test_summarize.py:73`
stubs the summarizer, or reuse the `FakeAgent` pattern from
`test_tool_session_concurrency.py:124`. Keep one key-gated live test
(`@pytest.mark.skipif` on the API key) if genuine end-to-end coverage is wanted,
but it shouldn't be the default path. The sentiment work added an autouse guard
in `conftest.py` that makes *sentiment* scoring a no-op in tests; the chat path
has no equivalent.

### Tool selection instructions are duplicated between chat and voice

**Surfaced 2026-07-28 by an over-escalation bug (since fixed).** A customer
typed *"hello I need help"* then *"I am not happy"* — no stated cause — and the
agent escalated immediately, telling them to wait a business day. Their next
message was *"My AC is broken"*, an ordinary request it could handle. The cause
was the wording *"the customer is upset or frustrated"*: an emotional state, not
an unmet need, so any displeasure qualified before the agent knew anything.

**The structural problem, which remains:** that instruction exists in **two
hand-maintained copies**, and fixing one fixed only half the product.

| Channel | Where the instruction lives | How it reaches the model |
|---|---|---|
| Web chat | the `handoff_to_human` **docstring** (`tools/messaging.py`) | LangGraph turns it into the tool's JSON schema every request |
| Voice | a **string literal** in `agent_config_service.py` (~`:559`) | baked into the Vapi assistant payload at deploy |

Both were reworded to match, and `tests/agents/test_handoff_instructions.py`
now asserts the key phrases appear on *both* sides — but that's a tripwire, not
a fix. The real fix is one source of truth: derive the Vapi tool description
from the tool's own docstring (or a shared constant) when building the assistant
payload, so a future edit can't reach chat while leaving the phone on the old
rule. Worth auditing the other tools in that payload for the same drift.

Related: this class of bug is invisible in the dashboard (item 16) — the only
evidence was a `tool_logs` row found by matching timestamps by hand, since
`tool_logs` has no `conversation_id` (see item 4).

Still open: a golden multi-turn conversation asserting that bare unhappiness
produces a clarifying question rather than a handoff. It was verified by hand
against a live agent, not by a test.

### `messages.created_at` is transaction time, so same-request turns tie

**Found 2026-07-28 while eyeballing sentiment output; pre-existing, not caused by
it.** `created_at` uses `server_default=func.now()`
([`models/base.py:29`](../api/app/models/base.py#L29)), and Postgres `now()`
returns **transaction start time** — not statement time. Every row inserted in
one request therefore carries a byte-identical timestamp. Real example: a chat
conversation's customer message and the AI greeting both stamped
`23:22:48.859707`.

Anything that orders messages by `created_at` gets an arbitrary order among ties:

- **`Conversation.messages`** (`order_by="Message.created_at"`) → the inbox
  "Latest Message" column can show the greeting instead of what the customer
  actually last said. Cosmetic, and the visible symptom that surfaced this.
- **`_db_messages_to_langchain`** ([`graph.py:243`](../api/app/agents/graph.py#L243))
  replays history in that same order — so turns written in one request can be
  fed back to the model out of sequence. Latent and more serious than the column;
  worth confirming how often two messages really do land in one transaction
  before deciding urgency.
- **Sentiment/summary freshness gates** compare "newest message vs stored stamp";
  ties make that comparison less precise, though both err toward rescoring.

Fix options, cheapest first: use `clock_timestamp()` instead of `now()` for the
column default; or add a monotonic per-conversation sequence column and order by
it (correct regardless of clock behavior); or set `created_at` explicitly in
Python at insert time. The sequence column is the durable answer — a timestamp
is the wrong key for "what order did these turns happen in."

**Related, phone calls (found 2026-10-02):** a call's transcript turns are saved
only when the end-of-call report arrives
([`vapi.py` end-of-call-report](../api/app/api/v1/vapi.py)), so every turn is
stamped with the call's end time. Anything written live during the call, like
the booking-link SMS `Message`, is stamped earlier and sorts above the AI's
greeting in the inbox (Clubhouse Golf, conversation `a5ddf572`). Vapi's
transcript messages carry their own timing (`time` / `secondsFromStart`); stamp
or sequence turns from that instead of insert time.

### Found by the eval harness (2026-09-30)

Full write-up with transcripts: `tasks/eval-run-summary.md` §4.

- ~~F2 `update_lead_intake` had no tenant check~~ — fixed: writes only to the
  conversation's lead or a lead of this business.
- ~~F3 `create_booking` told the model "a confirmation will be sent"~~ — fixed
  (nothing sends one). If customer confirmations are wanted, that is a feature.
- ~~F4 invented facts when the KB has no answer~~ — fixed in `search_knowledge`'s
  result text; the retrieval confidence gate is still open (next bullet).
- ~~F5 repeated handoffs re-texted the owner~~ — fixed: idempotent while the
  escalation is open.
- ~~F6 `none` mode stored `preferred_time`~~ — fixed server-side in
  `create_lead` and `update_lead_intake`.
- ~~F7 booking-link chat rule contradicted the tools section~~ — fixed (web chat
  only; voice prompt unchanged).
- ~~F8 reschedule kept the original technician~~ — fixed: hands over to a
  provider free at the chosen time.
- ~~F9 `create_booking` refusals wrote no `tool_logs` row~~ — fixed.
- F10 the model still passes a provider id as `lead_id` — mitigated by the
  existing conversation-lead fallback; no change.
- ~~F1 OpenAI org limit is 30k TPM for gpt-4o~~ — now 450k (seen 2026-12-13).
- **"Next week" can offer the day the customer is moving away from** (found
  2026-12-13). On a Sunday, a customer with a Monday appointment asks for a later
  day, then says "next week". `get_availability` starts at Monday, so the AI offers
  the same Monday, and the booking moves to another time that day. It fails
  `calendar_reschedule` whenever the evals run on a Sunday. Fix in code: when
  rescheduling to "later", leave out the current appointment's day.
- **The "paste the link as a plain URL" rule is mostly ignored** (found 2026-12-13).
  Web chat writes `[link](link)` in 18 of 25 runs before that day's prompt change and
  25 of 25 after. The widget shows both as the same clickable link, so customers see no
  difference. Either drop the rule or tidy the link in code.
- **Retrieval confidence gate:** chunks are too large for a similarity cutoff to
  separate answerable from unanswerable questions (`docs/EVALS.md` §10). Split
  the KB into smaller chunks, re-run `scripts/calibrate_knowledge_threshold.py`,
  then gate.
- **Judge calibration:** hand-label ~20 transcripts and measure agreement with
  the judge before trusting its scores for decisions.
- **Voice-path evals** from Vapi transcripts; **production outcome metrics**
  (booking completion, handoff rate) from `tool_logs`. Scenarios have no
  channel today, so voice-only prompt rules (caller-ID confirmation, texting the
  booking link) are covered by prompt-render tests only. Example of what that
  missed (2026-10-02): on a call, the agent asked for the name and confirmed the
  caller-ID number in the same turn, the caller answered only the number, and the
  booking link was texted as "Hi unknown". The prompt is fixed; a voice scenario
  should guard it.
- **Production evals** (grade real conversations, attribute the cause to
  Avansa's prompt or the business's): #35.

### Found by the Test Lab (2026-12-14)

- **Web chat answers before it saves the turn** (low). `POST /api/v1/chat/message`
  returns its reply, and only then does `get_db` commit. For a few milliseconds the
  new conversation can't be found (the lab's first poll got a 404). A customer who
  sends a second message within that moment could get "Conversation not found".
  Nobody types that fast, so it's unlikely in practice. Fix: commit inside the
  endpoint before returning. The lab works around it by waiting until the reply's
  message ids can be read back (`testlab/testlab/connectors/avansa.py`).
- **Web chat has no timeout on its Claude calls** (medium). `_build_llm` in
  `app/agents/graph.py` creates `ChatAnthropic` without a request timeout, so the
  library default applies: 10 minutes, with 2 retries. On 2026-12-14 one Haiku turn took
  111 s, and 5 Test Lab chats waited over 3 minutes for a reply, all in the same few
  minutes (Anthropic slow). A real customer would stare at the typing dots. Fix: set a
  request timeout (about 30 s) and send a "sorry, give me a moment / the team will
  follow up" reply when it runs out. Check the OpenAI client too.
- **The agent sometimes rewords the fixed gas safety words** (low). The words are meant
  to be said exactly. One run said "Jane, please leave the building now. If you smell
  gas, leave the building now. ...", repeating itself. Every safety step was still there.
- **The booking tool rejects vague dates** (low). `get_availability` returns "Unclear
  date_preference" for everyday phrases: "in a day or two", "next few days afternoon",
  "within the next few days" (3 of the reviewed runs). The agent recovers by asking for a
  specific day, which costs the customer a turn. Fix: have `_parse_date_preference` in
  `app/agents/tools/booking_tools.py` read "the next few days" / "a day or two" as a
  range starting today or tomorrow.
- ~~**The agent promises a "free" estimate the business never offered**~~ — **FIXED
  2026-12-15.** Asked for an install price, the agent rightly gave no number but offered
  "a free estimate visit", though the business facts never say it is free (3 of 16 price
  chats). `concierge.j2` now says words about cost ("free", "no charge", "included",
  discounts, waived fees) are prices too. Test Lab, price test 15 runs each: main 10/15
  (all 5 fails were "free"), the fix 15/15 with no "free" at all; the other 4 tests
  unchanged (8/8 on both).
- **Reschedule suggestions ignore "a later day"** (low). A customer booked for Tuesday
  said "I'm busy then, can we move it to a later day?" The agent offered "later today,
  tomorrow, this week, or next Monday": today is earlier and tomorrow is the busy day.
  The AI customer then picked "later today" and the agent moved it there. The agent did
  what was asked, but its suggestions led the customer the wrong way. Fix in the prompt
  or the reschedule flow: after "a later day", offer only days after the current booking.
- ~~**The agent quotes the $129 visit fee as the price of the repair**~~ — **FIXED
  2026-12-17.** The service list showed a bare "$129" and only the fact sheet said it was a
  diagnostic fee (3 of 9 booking chats got it wrong). Services now carry a `price_note` the
  agent must say with the price ([features/services.md](features/services.md)), and the Test
  Lab asks `price_says_what_it_covers` in three tests. Confirmed live: 15 chats, the price
  came up in 12 (19 messages), explained every time.
- **The agent says it added an address before saving it** (low, seen once in 15 chats,
  2026-12-17). After booking, the customer gave an address; the agent answered "I've added
  1840 108th Ave NE ... to your visit" without running a tool, then saved it one turn later
  with `update_lead_intake`. A customer who closes the chat in between leaves the technician
  with no address. Start it if it shows up again: tell the agent to save new details in the
  same turn, before confirming them (as `create_lead` already is in `none` mode).
- **The agent's service list is one long line** (low). In `concierge.j2` the line break after
  each service is dropped (Jinja's `trim_blocks` removes it after the closing `endif`), so
  the agent reads "approx 90 min- **Seasonal Tune-Up**: $89–$89, ...". A fixed price also
  shows as a range ("$89–$89"). Agents seem to cope, but a long list is easier to misread.
  Fix: end the line with `endif +%}` and show one number when both are equal. It changes
  every business's instructions, so it needs a Test Lab comparison and a Vapi redeploy.

## Next up — Group B: reliability & correctness

- **P3 — Dedicated live-transfer bridge number** (2026-11-19). The bridge is
  the shared toll-free (888) 618-8356, which also sends every alert text, so
  a team member calling back "the number that texted me" hears "this call
  couldn't be connected", and toll-free minutes cost about 2x local. Before
  live transfer is on for real customers: buy a local number for the bridge,
  move the voice webhook and `LIVE_TRANSFER_BRIDGE_NUMBER` to it, and give
  the toll-free a proper voice answer. Config only, no code. Details:
  [features/live-transfer.md](features/live-transfer.md), "The bridge
  number".
- **P2 — The AI doesn't know a request was already claimed** (2026-11-19).
  If the customer calls the business's Avansa line again after a team member
  claimed their request, the AI treats it as a fresh call (nothing in the
  prompt or tools reads `escalation_claimed_by`), so it may take the message
  again and alert everyone a second time instead of saying "Tom from the team
  is calling you back".
- **P3 — Call customers back from the business number** (2026-11-19, product
  decision). The claim page's Call button dials from the team member's own
  cell, so the customer sees their personal number. Option: Twilio
  click-to-call (ring the team member, then bridge to the customer with the
  business's Avansa line as caller ID). Also counts against the Twilio
  concurrency limit (2 calls).
- **P1 — Try live transfer on a real call before turning it on anywhere**
  (2026-11-08). Phase 3 is unit-tested and its call script was walked through
  locally, but no real call has gone through it. With David's phone: put him
  on Mike's HVAC's alert list with "Takes live emergency calls", set Live
  transfer to Always, call the AI line and say there's a gas smell. Check:
  the intro plays; his phone rings from the Avansa line with a heads-up text;
  the screening message plays and "1" connects; not pressing 1 moves on; with
  nobody answering, the fallback plays and the urgent alert arrives. Also
  confirm Vapi's call ends cleanly when the call is redirected (its
  end-of-call report should still arrive).
  - **Tried 2026-11-18: FAILED, keep live transfer off everywhere.** A
    scripted Twilio caller (+1 888-618-8356) rang Mike's HVAC's prod line,
    with live transfer on Always for 2 minutes (reverted, drift clean=10).
    Conversation `d6216734-8a9d-489f-acb7-ab26d67565bc`, Twilio call
    `CA129d48a2e559ca1b560356be2371ad8a`, Vapi call
    `01a1f224-42cb-7000-818e-84be372851f6`. What happened:
    1. **The call drops at the handover (blocker).** `redirect_call` moved
       the call to `/transfer/{id}/start` and Twilio fetched it (correct
       TwiML: intro, `<Dial>` with screening). But the call ended within a
       second, before the `<Dial>` placed any call to the person. Twilio's
       call events show a second API update to the call in the same second,
       right after Vapi's stream-stopped callback: most likely Vapi hanging
       up the call it thinks it still owns (Vapi logged `endedReason:
       customer-ended-call`). Not confirmed which update was whose (Twilio
       hides the parameters). Next step: find a way to hand the call off
       that Vapi doesn't undo, e.g. Vapi's own transfer to a number of ours
       that serves the call script, or telling Vapi to drop its stream
       without hanging up. Then re-run this test.
    2. **The AI escalated twice and skipped the callback details.** It
       called `transfer_to_team` and `handoff_to_human` in the same turn,
       and passed "unknown" for name and phone, skipping step 3 of the
       Emergencies section (get name and number first). Needs an eval case
       plus a code guard (e.g. `transfer_to_team` refusing without a name
       and number, and `handoff_to_human` refusing while a transfer runs).
    3. **The heads-up text went out for a ring that never happened, and
       its wording invites a texted "1".** David got "incoming Avansa
       transfer from A caller - gas smell in basement. Pick up and press 1
       to take it." from the shared SMS number at the moment the call
       dropped, then replied "1" by text, which does nothing. Fix: send the
       text only once the ring really starts (the `<Number>`
       statusCallback's `ringing` event, not when `/start` is served), say
       which number will call ("Answer the call from (425) 534-5024 and
       press 1 on the call"), and reply to a texted "1" with a short "press
       1 on the call, not by text". "A caller" came from the missing name
       in point 2.
  - **Fixed in code 2026-11-18** (all three points; see
    [features/live-transfer.md](features/live-transfer.md)): the handover is
    now Vapi's own transfer to a bridge number, `transfer_to_team` asks once
    for a missing name/number and `handoff_to_human` refuses mid-transfer,
    and the heads-up text waits for the ringing callback with the new
    wording (a texted "1" gets guidance). Bridge set up in prod 2026-11-19
    on the toll-free (888) 618-8356 (voice webhook + Railway
    `LIVE_TRANSFER_BRIDGE_NUMBER`).
  - **Re-test 2026-11-19: the code worked; Twilio refused the call.**
    Scripted caller from the dev line (+1 425-474-7769), conversation
    `6cbb33f3…`, Twilio call `CA9f459cf3e2013b7c306dcc1a0344abe4`, Vapi call
    `01a1f29b-7ecd-7334-a543-804104316af0`. The AI asked for the name and
    number, called `transfer_to_team` once (no double escalation), and Vapi
    transferred to the bridge with the caller's number as caller ID
    (`endedReason: assistant-forwarded-call`). But Twilio refused the dial to
    the bridge as "busy" with error **10004, call concurrency limit
    exceeded**: the account's only Trust Hub profile is a *Starter Customer
    Profile* (individual), which caps simultaneous calls. The refusal came on
    the third call leg (script, Mike's line, the bridge dial), so the cap
    looks like 2. The 2-minute handover check then sent the urgent alert as
    designed. Blocked on the P1 "Twilio concurrency limit" item below; re-run
    after that.
- **P1 — Twilio account limits simultaneous calls (Starter profile)**
  (2026-11-19). Twilio error 10004 on the live-transfer re-test: our account's
  only Trust Hub profile is a Starter (Individual) Customer Profile. Twilio's
  concurrent-call caps: no profile 2, **Individual 3**, Business unlimited
  (accounts upgraded on or after 2026-02-03). Sole proprietors are routed to
  the Individual profile, so that doesn't lift it. A live transfer needs 4
  calls at once (customer in, Vapi's dial to the bridge, the bridge leg, the
  dial to the team member), so it can't work at all under 3, in prod or in
  testing (one account). It also caps normal traffic: a 4th simultaneous
  caller across all pilots gets a busy signal.
  **David's step (pick one):** (1, recommended) form a company (LLC or
  Delaware C-corp; likely needed for a16z anyway), get its free EIN, then
  submit a **Primary Business Customer Profile** (Twilio console → Trust Hub
  → Customer Profiles: legal name, EIN, address, authorized representative);
  (2) ask Twilio support to raise the limit on the Individual profile; (3) a
  sole-proprietor EIN (free, irs.gov), unconfirmed whether Twilio accepts it
  for a Business profile. No code workaround keeps ring-in-turn + fallback.
  **Then Claude:** confirm the new limit (re-place a 3+-leg test call; no
  10004 in Monitor → Alerts), then re-run the live-transfer test
  ([features/live-transfer.md](features/live-transfer.md), "Next steps").
  Watch `live_transfer.bridge_unmatched` in the logs: it means Vapi's
  transfer arrived with a caller ID we didn't expect.
- ~~**P2 — Agent invents "we only do residential" for commercial requests**~~
  — **FIXED 2026-11-15.** `handoff_to_human`'s description no longer lists
  "commercial jobs" (now "something not in this business's service list"),
  and `concierge.j2` says to decide scope only from Services offered and,
  when handing off, not to explain why or describe what the business does.
  A first version that named "residential" as the example made it worse
  (2/6 still said it); the version without an example scored 8/8 with no
  mention (main: 3/4).
- **P2 — On a Sunday, "next week" and "later" offer the same day as the
  booking being moved** (found 2026-11-15 in evals). `calendar_reschedule`
  failed the same way on `main` and on the prompt-fix branch (main 3/4,
  branch 1/4; noise in which phrase the simulated customer used): run on a
  Sunday, `get_availability(date_preference="next week")` resolves to
  Monday, i.e. tomorrow, the existing booking's own day, and "later" logs
  `date_preference.parse_failed`. The agent then offers and books Monday.
  Fix in the date-preference parser (`booking_tools.py`): "next week" on a
  Sunday should mean the week after tomorrow's, and when rescheduling,
  "later" should start after the current booking's day. Add a frozen-clock
  test for Sunday.
- ~~**P3 — Phone transcript messages all share one timestamp**~~ —
  **FIXED 2026-11-15.** Each phone transcript line is saved with Vapi's own
  `time` for it (when it was spoken), and every message without an explicit
  time gets a Python-side `created_at` from `app.models.next_message_time()`,
  strictly increasing in the order messages are added. So messages saved in
  one request (a web chat turn: greeting, customer, reply; a whole phone
  transcript) no longer tie, and ordering by time is reliable in both
  directions. No migration (the database default stays as a fallback).
- ~~**P3 — Test suite: the SQLite type swap is order-dependent**~~ —
  **FIXED 2026-11-15.** `evals/isolated_db.py` now gives each Postgres-only
  column a SQLite *variant* once, at import, before any model is built,
  instead of replacing types at the first `create_all`. The workaround
  fixture in `tests/agents/test_emergency_escalation.py` is gone. Regression
  test: `tests/test_sqlite_type_variants.py` (runs the old failing order in
  a fresh interpreter). Side benefit: `pg`-marked tests keep native Postgres
  types even after SQLite tests ran in the same process.
- ~~**P2 — Agent says "I've saved your information" without calling
  create_lead**~~ — **FIXED 2026-11-15.** The prompt itself told the agent
  to say "I have your information saved", unconditionally. Now it may say
  so only after a saving tool succeeded, and in `none` mode it calls
  create_lead in the same turn the three details arrive. Eval
  `pinned_no_emergency_on_routine_noise`: 12/12 (main 6/12).

- ~~**P2 — Check that Supabase's public data API can't read our tables**~~
  — **FIXED 2026-11-15.** Checked prod directly: all 22 tables had
  row-level security off and the `anon` and `authenticated` roles could
  SELECT every one of them (Supabase's default grants), so anyone with the
  public key from the dashboard's JavaScript could read every business's
  data. Nothing leaked that night only because Supabase's Data API was
  failing (PGRST002). Migration `07156adef03f` turns on row-level security
  everywhere and revokes the public roles' access, including on tables
  added later. How to verify: `docs/OPERATIONS.md` §6 "Supabase public API
  lock-down".

9. **Booking minimum lead time (padding from "now")** — a slot shouldn't be
   bookable if it starts within the business's gap/travel-time window from the
   current moment. Today the gap only pads *between existing bookings*, not between
   *now* and the next slot. Touch points: the availability walk in
   `api/app/adapters/booking/native.py` (skip candidates where
   `start_time < now + appointment_gap`) and the re-verify in `create_booking`. Add
   a regression test in `api/tests/agents/test_booking_tools.py`.
10. **Rename `update_lead_change_request`** → e.g. `record_reschedule_or_cancel_request`.
    Opaque name. Code change across the tool registry (`api/app/agents/tools/`), the
    Vapi tool schema in `agent_config_service.py`, `concierge.j2`, and tests.
11. ~~**Proactively renew the Google Calendar watch subscription**~~ — **SHIPPED 2026-11-15** as the scheduler job `gcal_watch_renewal` (`app/services/calendar_jobs.py`, every 12 hours). Original entry: — renewal only
    happens inside the webhook handler (`integrations.py:409`), so if the channel
    expires while the service is down (or the calendar is quiet >7 days), inbound
    sync silently stops until reconnect. Add a scheduled job that re-subscribes any
    integration whose `push_config_json.expiry_ms` is within the renewal window.
    See `docs/ARCHITECTURE.md` §6 "Known limitation."
12. ~~**Respect Google-calendar blocks in availability (free/busy cross-check)**~~ — **SHIPPED 2026-11-15** (`google_busy_windows`; reads events rather than free/busy so Avansa's own booking events can be skipped; see ARCHITECTURE §7). Original entry:
    availability is computed only from our `bookings` table
    (`google_calendar.py:196` delegates to native, never reads Google free/busy),
    so a block/PTO placed directly on the connected calendar doesn't stop the AI
    from booking over it. Fix: query `freebusy` for the window and subtract busy
    ranges before offering slots (and re-check in `create_booking`).
    See `docs/ARCHITECTURE.md` §7.
13. **Per-provider calendars (opt-in) + hybrid free/busy** — move `Integration` from
    business-scoped to optionally provider-scoped so each tech connects their own
    Google calendar. Lighter interim: keep writing to one business calendar but read
    each provider's free/busy read-only for conflict-checking. Only when a customer
    has multiple techs on separate calendars. See `docs/ARCHITECTURE.md` §6
    "Design decision — calendar scope."
14. **Drop the 6-slot cap on multi-day availability scans** — a named single day is
    now enumerated in full, but open-ended scans still stop at
    `MAX_AVAILABILITY_SLOTS = 6` (`booking_tools.py:19`). Since `"this week"` is the
    tool's *default* `date_preference`, the most common first call looks at only the
    6 earliest openings, so the two options it spreads across are both in the first
    three hours (e.g. 8:00 and 9:30 AM) and the response has to fall back to "more
    times may be open" instead of a real count. A week scan is ~280 in-memory
    iterations, so the cap buys nothing: remove it and let `_coverage_note` report
    the first day's true total. Extend `api/tests/agents/test_availability_coverage.py`.
15. **Intake loops when a name isn't recognized** — if the customer's answer doesn't
    read as a name, the agent repeats *"Could you please provide your name so I can
    assist you further?"* verbatim on every subsequent turn and discards the phone
    number and address given in the meantime. Two rules broken at once: `concierge.j2`
    says to vary re-prompt phrasing, and information offered out of order should still
    be captured. Found while smoke-testing prod on 2026-07-25. Touch points:
    `concierge.j2` intake block; a golden conversation covering out-of-order intake
    (see item 2).
16. **Escalations are invisible in the dashboard — SHIPPED 2026-09-26.**
    `conversations.escalation_status` / `escalation_trigger` / `escalation_reason` /
    `escalation_handled_at` (migration `49b9087bedef`), written by
    `handoff_to_human` (`api/app/agents/tools/messaging.py`), with the non-UUID
    `vapi.py:327` fallback guarded. Amber "Needs human" badge + filter on the
    Inbox list (`web/app/app/inbox/page.tsx`) and a banner + "Mark handled"
    server action on the detail page (`inbox/[id]/page.tsx`). Tests in
    `api/tests/agents/test_handoff_to_human.py`.
    Shipped differently from the original design in two ways, both deliberate:
    (a) no `escalated_at` — a live escalation happens within minutes of the
    conversation, so `created_at`/`updated_at` were judged good enough for age
    and recency (a multi-day web-chat thread would make this a poor proxy;
    add the column if that bites); (b) the **lead-list surface was dropped** —
    this shipped as an Inbox-only feature, so an escalation on a conversation
    that never became a lead (an out-of-scope call) is still findable, but
    there is no "Needs human" badge/filter on `/leads` yet. Worth adding if
    owners start expecting to triage from the Leads view instead of the Inbox.

    **(b) closed 2026-09-28.** Shipped a shared `EscalationToggle`
    (`web/app/components/escalation-toggle.tsx`) — bidirectional, not just a
    read-only badge — on Leads (list + detail), Bookings (list + detail), and
    upgraded Inbox's badge/"Mark handled" button to the same control, so an
    owner can flag or clear "needs human" from any of the six surfaces.
    Triggered by a real incident: a customer said "I want to talk to a human"
    in chat and the Inbox showed "Unknown customer" with nothing to call back
    — see the `handoff_to_human` contact-capture fix shipped the same day
    (`api/app/agents/tools/messaging.py`).
17. **Dev/prod Python split — decide 3.12 vs 3.14** — the local `api/.venv` is built
    on Python 3.14 (uv, homebrew `python@3.14`) while `api/Dockerfile:7` pins
    `FROM python:3.12-slim`, so production runs a minor behind dev.
    `requires-python = ">=3.12"` accepts both, so nothing fails loudly — the risk is
    a "works locally" bug from a 3.13/3.14 stdlib or syntax feature that the prod
    image can't run, surfacing only at deploy. Also `api/Dockerfile:4` still claims
    the image "matches the local toolchain (uv + Python 3.12)", which is now false
    either way. Two ways out: (a) bump the base image to `python:3.14-slim` and
    redeploy Railway to confirm every wheel builds, or (b) keep prod on 3.12
    deliberately and just correct the stale comment. Docs were updated to describe
    the split on 2026-07-26; the code decision is still open.
18. ~~**"afternoon" trips the "after" matcher in `_relative_time_direction`**~~ —
    **DONE 2026-07-26.** `"after"` is a substring of `"afternoon"`, so every
    afternoon request was tagged `relative_direction: "after"`; inert alone, but a
    truthy direction makes the turn inherit the previous anchor clock time
    (`booking_tools.py:722`), so **"anything around 2pm?" → … → "what about
    Wednesday afternoon?"** kept only slots after 2:00 PM and silently dropped the
    early-afternoon ones. Fixed by `\b`-anchored matching in
    `_relative_time_direction`. Regression test is the two-turn sequence
    (`test_get_availability_afternoon_does_not_inherit_earlier_anchor_time`) — the
    pre-existing single-turn afternoon test passed throughout, which is why this
    survived. See `docs/ARCHITECTURE_DETAILS.md` §3.
19. **Confirm whether `assistant-request` is reachable, then finish the decision** —
    the handler at `vapi.py:235` renders a fresh assistant per call, but nothing
    triggers it today: the deployed assistant subscribes only to
    `end-of-call-report`, `status-update`, `hang`, `tool-calls`
    (`agent_config_service.py:608`), `provision-phone` binds numbers to a static
    `assistantId` (`agents.py:167`), and `docs/vapi-setup.md` creates the API key
    with **Transient Assistant: OFF**. Consequence: the debounced deploy-on-save
    (`settings-tabs.tsx:101`) is the *only* thing keeping voice current, and a failed
    deploy leaves the phone on the previous prompt/tools/booking mode while the
    dashboard shows the change saved (the `PATCH` succeeds independently). Two steps:
    (a) check the Vapi dashboard for any number hand-configured to a server URL —
    if none, this path is dead in prod; (b) then either wire `assistant-request`
    deliberately (per-call freshness, no redeploy) or delete the handler and make
    deploy failure loud — surface a sync error in Settings rather than relying on the
    "Last synced" timestamp (`settings-tabs.tsx:2157`) being noticed. Documented in
    `docs/ARCHITECTURE_DETAILS.md` §11; found 2026-07-26.
20. ~~**Web chat restarts from scratch on any page navigation**~~ — **FIXED 2026-11-15**: the widget saves the conversation id in `sessionStorage` (one key per business), and on load asks `GET /chat/messages?include_customer=true` for the whole chat and shows it again. A saved id the server no longer knows is dropped and the visitor starts fresh. Original entry: — the widget holds
    `conversationId` in React state only (`web/app/app/widget/page.tsx:81`); nothing
    persists it (no `sessionStorage`, `localStorage`, or cookie anywhere in `web/`).
    `widget.js:13-20` injects the iframe on every host page load, so the component
    remounts and posts `conversation_id: null`, and `chat.py:94` creates a brand-new
    conversation with a fresh greeting. **Repro:** on a multi-page business site,
    start a chat on Home ("my AC is out", give name + phone), click through to
    Services, and the widget greets you from scratch with no memory of any of it —
    the dashboard shows two unrelated conversations from the same visitor and the
    agent re-runs intake. Also fires on refresh, tab close, and a second tab; the
    back button usually survives via bfcache, which is not something to rely on.
    Nothing errors, so this is invisible unless you read the transcripts. Fix:
    persist `conversationId` in `sessionStorage` keyed by `businessId` and send it on
    the next load — session scope matches a chat session (survives in-site navigation
    and refresh, dies with the tab). `localStorage` would also survive a browser
    restart, which needs an age cap so a visitor returning days later doesn't resume
    a stale thread. Note this is *within-session* continuity only; recognizing a
    returning customer across sessions is item 6. Found 2026-07-26.
21. **Provider assignment is an accident of sort order, and ignores skills** —
    **(a) SHIPPED 2026-11-16:** services carry `required_skills_json` (owner
    picks from staff skills in Settings → Services & Pricing; empty = anyone,
    the default for every existing service). Both availability adapters
    drop providers without every required skill via `provider_can_perform()`,
    and `create_booking` re-checks through the same path. Staff skills are
    editable under Appointment Booking; onboarding specs take
    `required_skills`. **(b) and (c) SHIPPED 2026-11-15:** when several providers are free at a
    time, the one with the fewest booked minutes that day is offered, and
    provider id breaks a remaining tie (`_dedupe_slots_by_time`,
    `_booked_minutes_by_provider_day` in `booking_tools.py`). **(a) skill
    filtering was blocked on a data decision (resolved above: a new field
    rather than reusing roles):** services list
    *roles* in `resources_required_json` (`["technician"]`,
    `["chiropractor"]`) while providers list *skills* in `skills_json`
    (`["chiropractic", "acupuncture"]`); the two vocabularies never match,
    so a filter today would remove every provider. Needs a decision on
    where a service's required skill lives (a new field, or making
    `resources_required_json` hold skills) and how owners set it. Original
    entry: when
    two providers are free at the same time, `_dedupe_slots_by_time`
    (`booking_tools.py:22`) keeps the first slot per `(start, end)`, so the winner is
    decided by whatever order the list happens to be in. On the normal path that's
    `(start, provider_name)` (`:818`) — the **alphabetically first** name wins every
    contested slot. On the around-a-time path the sort is by distance from the anchor
    only (`:810`), so ties fall back to Postgres row order; the provider query has no
    `ORDER BY` (`agents/adapters/native.py:74`), so that is unspecified. Three
    consequences: no assignment policy was ever chosen; **no load balancing** (one
    tech is booked solid before another gets anything); and **`skills_json` is never
    read** — it's seeded and exposed via the API (`schemas/__init__.py:263`) but the
    availability walk loads *all* providers, so anyone can be booked for any service.
    Fix, in order: (a) filter by skill — a correctness gate, do this first; (b) rank
    explicitly, least-loaded-first (fewest booked minutes that day) as the default,
    or round-robin as a cheaper approximation; (c) stable final tiebreak on
    `provider.id` so repeat requests are reproducible. The ranking step is also where
    travel-time optimization belongs later ("prefer the tech already working near
    that address"), which is the real win for field service. Note a customer with no
    preference never picks a tech — dedupe hides the alternatives — and that stays the
    right V1 call; a customer who names someone gets only that person's slots via
    `get_availability(provider_name=...)` (added 2026-09-15). Documented in
    `docs/ARCHITECTURE_DETAILS.md` §7; found 2026-07-27.
22. **Vapi idle-timeout races with slow-to-answer customers, causing repeated
    "are you there?" prompts and dropped answers** — `messagePlan.idleTimeoutSeconds`
    is set to 10 (`agent_config_service.py` → `render_vapi_assistant`). Found
    2026-09-27 investigating a real call (Tom, Mike's HVAC,
    lead `d80f2bc4`) where the customer had to repeat both "urgent" and his
    name. Pulled the raw per-message timestamps from Vapi's own call log
    (dashboard.vapi.ai → assistant → Logs → the call → **Messages** tab,
    which is the only sub-tab with full user+bot timestamps; **Transcripts**
    only renders bot turns). Two distinct patterns showed up:
    - A genuine 10.4s silence before the "urgent?" question got answered —
      the idle prompt fired correctly, not a bug.
    - A real race on the name question: the customer said "Tom." exactly
      9.82s after the question — 0.18s under the 10s threshold — but the
      idle message ("I'm still here whenever you're ready") fired 220ms
      *after* the customer had already finished speaking, and a **second**
      idle message fired ~10s after that. "Tom." was never consumed as the
      answer; only when the customer re-answered more fully ("My name is
      Tom.") did the agent respond. This is a coordination bug between
      Vapi's idle timer and its own turn-taking/transcription pipeline, not
      our prompt or backend — the only lever we have is the config value.
    - Proposed fix: bump `idleTimeoutSeconds` from 10 to ~15. Based on this
      call's actual gaps (9.82s and 14.18s response latencies), 15s would
      have avoided both repeats here. Tradeoff: a customer who's truly gone
      silent waits 5s longer before the assistant checks in.
    - **Deliberately not changed yet** (2026-09-27, explicit call) — one
      observed instance isn't enough to justify a live behavior change for
      every business. Revisit if this pattern shows up again; the Messages-tab
      method above is the fastest way to confirm it's the same root cause.
23. ~~**`GET /api/v1/conversations` — one bad row 500s the whole Inbox.**~~ —
    **SHIPPED 2026-09-27.** `list_conversations`
    (`api/app/api/v1/conversations.py`) now validates each row individually
    (`ConversationRead.model_validate(row)`), skipping and structlog-warning
    (`conversations.list.invalid_row`) on any row whose `channel` falls
    outside `Literal["chat", "phone", "sms"]` instead of 500ing the whole
    list. Regression test:
    `test_list_conversations_skips_row_with_invalid_channel`
    (`api/tests/test_api_conversations.py`). `get_conversation` (single-row
    detail) inherits the same `Literal` and was deliberately left as-is —
    a bad row there breaks only that one detail page, a different and lower
    severity failure than wiping out the whole Inbox list; revisit if it
    becomes a real complaint.
24. **Vercel deploys (dashboard + landing) are not gated on CI.** Railway
    waits for `ci.yml` to go green before deploying the API; Vercel's git
    integration deploys on push to `main` regardless — a typecheck-breaking
    push still ships to `business.avansa.ai`/`avansa.ai`. No repo-side config
    drives the Vercel deploy today (a project-level setting), so closing this
    means either using Vercel's own "Ignore Build Step" hook to check a CI
    status, or moving to a GitHub Actions-driven deploy. Documented as a
    known gap in `README.md`'s CI/CD section 2026-09-28; not yet fixed.
25. **Live smoke test still owed: `handoff_to_human` contact-capture +
    Needs Human toggle, end to end, together.** Both shipped and unit/browser
    tested separately 2026-09-28, but nobody has run the actual original
    repro since: open a demo page cold, say "I want to talk to a human,"
    confirm the agent asks for name/callback number, then confirm the Inbox
    row shows a real customer (not "Unknown customer") and the Needs Human
    toggle reflects it correctly across Leads/Bookings/Inbox. Quick, worth
    doing before considering this fully closed.
26. ✅ **Done 2026-11-08** (Phase 2.1 of `docs/plans/escalation.md`: the
    `alert_recipients` table and Settings → Team & alerts; per-event choice
    stayed business-wide, not per person). **Multiple notification recipients, each with their own channel
    preference (SMS/email).** Real-time owner SMS alerts shipped 2026-09-28
    (escalation/booking/lead events; see `app/services/owner_notifications.py`)
    but hold exactly one phone number at `settings_json.notification_phone`.
    Many businesses want more than one person alerted (owner + dispatcher,
    both techs on a 2-person crew) and not everyone wants the same channel.
    Proposed model — no DB migration, same settings_json pattern as
    `booking_mode`: replace the single phone with
    `settings_json.notification_recipients`, a list of
    `{name, phone, email, channels: ["sms","email"], events: ["escalation","booking","lead","every_conversation"]}`.
    `notify_owner()` becomes a fan-out over the list instead of a single
    send. Settings → Notifications tab becomes a small repeating row editor
    instead of one phone field. Moderate effort (~half a day): touch points
    are `app/models/__init__.py` (replace the two accessor functions),
    `app/services/owner_notifications.py` (fan-out), and
    `web/app/app/settings/settings-tabs.tsx` (`NotificationsTab`). Do this
    before or alongside #27 (email) since email is just a second channel on
    the same recipient list, not a separate settings surface.
    **Superseded 2026-11-08:** folded into Phase 2 of
    `docs/plans/escalation.md` (ordered list, claim link, staff consent).
27. **Email notification channel via Resend.** No email-sending capability
    exists anywhere in this codebase today (confirmed 2026-09-28 — no
    SendGrid/SES/Postmark/fastapi-mail, nothing). Recommend Resend: simplest
    REST API of the mainstream options, generous free tier, and — like
    Twilio in `app/services/sms.py` — callable directly over `httpx` with NO
    new SDK dependency, matching this codebase's existing pattern (raw REST,
    no vendor SDK) rather than adding one. Needs: `RESEND_API_KEY` in
    `.env`/Railway (a real external account only the business owner of this
    repo can create — not something to attempt unattended), a
    `send_email(to, subject, body)` function mirroring `send_sms`'s
    no-op-without-creds shape, and a `notify_owner_email` path alongside the
    SMS one in `owner_notifications.py`. Naturally sequenced after #26 (email
    is a channel on the recipient list, not its own feature). Effort:
    ~2-4 hours once the account/key exists; the code path is simple, the
    account signup is the only part that can't be done from here.
28. **Appointment reminder SMS to the customer (e.g. "24h before").**
    *(2026-11-08: the scheduler now exists, `app/services/scheduler.py`; the
    "no scheduler" blocker below is gone. A reminder is a `scheduled_tasks`
    kind.)* Distinct
    from owner notifications above — this texts the *customer*, not the
    owner, to reduce no-shows. The biggest of these three: this codebase has
    no scheduler/cron anywhere (confirmed 2026-09-28) — every existing
    background-ish job runs inline in a request (e.g. lazy sentiment scoring
    on `GET /conversations/{id}`), and the one prior attempt at recurring
    background work, the missed-call-recovery follow-up dispatcher, was
    built once and deliberately parked (`docs/PARKED_SMS_FOLLOWUPS.md`,
    `docs/parked/sms_followups_pipeline.patch`, 2026-06-21) rather than left
    running — read that parking rationale before reviving the pattern here,
    since whatever conflict parked it then may still apply. Needs, in order:
    (a) a scheduler (Railway cron trigger hitting an endpoint is the
    lowest-lift option given no queue infra exists — see PRD's Inngest/
    Trigger.dev "not yet wired" note before reaching for either), (b) an
    owner-configurable lead time — `settings_json.reminder_hours_before`
    (e.g. 24), surfaced in Settings → Appointment Booking, (c) a dedup
    mechanism so a booking is reminded exactly once
    (`bookings.reminder_sent_at`, one new nullable column — this one item
    genuinely does need a migration, unlike everything else in this
    session's work). **Confirm/decline/reschedule is a separate, larger
    follow-on, not part of a first cut:** the reminder text itself (V1) is
    one-way. Two-way (reply CONFIRM/RESCHEDULE) needs inbound SMS reply
    parsing on top of the existing `POST /api/v1/sms/inbound` webhook (today
    only handles STOP/START opt-out keywords) routed back into
    `update_lead_change_request`'s existing reschedule/cancel path — real
    reuse, but real additional scope. Recommend shipping the one-way
    reminder first and measuring whether no-shows actually drop before
    building two-way handling.
29. **Outbound marketing SMS/email to a customer list.** *(Expanded 2026-10-01
    in "Customer campaigns" under Feature requests.)* Raised by a prospect
    (2026-09-28) who wants to blast their existing customer list with
    promos/announcements. **Flagging before this gets prioritized: this is a
    different compliance category from everything built so far, not just a
    bigger version of it.** Every SMS this codebase sends today (customer
    booking links, owner alerts, the future appointment reminder in #28) is
    transactional/conversational, sent from the shared Twilio number under
    its existing A2P 10DLC registration. Marketing/promotional SMS is a
    *separate* campaign use-case carriers classify and register
    differently, with stricter opt-in-consent rules (TCPA) — sending
    promotional content through the transactional campaign risks the shared
    number (used by every pilot business) getting throttled or shut down by
    carriers. Needs a real decision, not just an engineering estimate: likely
    a second registered campaign (or per-business number, which also solves
    the "every business shares one Avansa number" limitation this doesn't
    surface yet at pilot scale), explicit consent capture separate from the
    existing conversational opt-in, and unsubscribe handling per campaign.
    Email has none of the SMS carrier-registration issue but inherits its own
    version (CAN-SPAM unsubscribe-link requirements) — lower-risk starting
    point if this gets built, and depends on #27 (email channel) existing
    first either way.
30. **Customers tab / lighter CRM surface.** Raised by a prospect (2026-09-28)
    **Planned 2026-11-16 in `docs/plans/contacts-and-campaigns.md` (M1); that plan supersedes this entry.**
    who wants a place to see all their customers, not just leads/bookings
    derived from conversations. **Direct tension with this repo's own stated
    scope**: `CLAUDE.md` working principle #1 and PRD §18 both explicitly
    list "not a CRM replacement" as a non-goal — worth re-reading those
    sections before greenlighting this, not just estimating the build.
    A `Customer` model already exists (`app/models/__init__.py`) and is
    already visible indirectly via Leads/Bookings; the ask here is a
    dedicated list/detail view of customers as first-class records
    (search, history across multiple leads/bookings, notes) rather than only
    reachable through a lead. If this gets greenlighted, keep it a *read
    surface over the existing Customer model* — not a new system with its own
    pipeline stages, tags, or fields, which is where "CRM replacement" scope
    creep actually starts.
31. **Outlook Calendar integration.** Raised by a prospect (2026-09-28) whose
    business runs on Outlook/Microsoft 365 rather than Google Calendar. The
    cleanest of these three to build: the adapter pattern already supports
    multiple calendar backends by design —
    `app/adapters/booking/factory.py` picks an adapter per-business based on
    the `Integration` row's provider, and `GoogleCalendarAdapter`
    (`app/adapters/booking/google_calendar.py`) is the existing template to
    mirror (OAuth flow, token refresh, push-notification/webhook
    subscription, free/busy). Would be a new `OutlookCalendarAdapter` against
    Microsoft Graph API (`/me/calendar/events`, delta queries or Graph
    webhooks for sync) plus a new OAuth app registration in Microsoft Entra
    (Azure AD) — same shape of effort as the original Google Calendar
    integration took, not a small add. `docs/google-calendar-setup.md`
    documents everything the Google side needed (OAuth app publishing to
    avoid 7-day token expiry, webhook renewal); expect an Outlook equivalent
    of each step.
32. **Twilio delivery-status webhook for owner alerts (and all SMS).** The
    conversation page's "Owner Alerts" trace (`state_json.owner_notifications`,
    added 2026-09-29) records `send_sms`'s status at send time, and "sent" only
    means Twilio *accepted* the message. Found live: an escalation alert was
    accepted, then failed async with 30044 (trial length cap) — the owner never
    got it, yet the trace would say "Sent". Fix: pass `StatusCallback` on the
    Twilio send, add `POST /api/v1/sms/status` (signature-validated like
    `/sms/inbound`), and update the matching trace entry by `sid` to
    delivered/undelivered/failed with the error code. Needs a sid→conversation
    lookup (scan is fine at pilot volume; an index table if not). ~half a day.

    **Implemented (2026-09-29).** `send_sms` now adds
    `StatusCallback={webhook_url}/api/v1/sms/status` when `webhook_url` is set;
    `POST /api/v1/sms/status` (signature-validated, see #33) updates the
    matching `owner_notifications` entry by sid. The scoping pass above assumed
    a Postgres JSONB containment lookup (`state_json @>`), but the test suite
    runs against SQLite in-memory and JSONB containment is Postgres-only —
    swapped for a small `sms_delivery_receipts` lookup table (sid →
    conversation_id, written at send time), which is DB-agnostic and mirrors
    the existing `SmsOptOut` pattern. A concurrent alert-append + status-update
    on the same conversation's `state_json` is a real read-modify-write race,
    so both writers take `select(...).with_for_update()` (same pattern as
    `agent_config_service.py`, a no-op on SQLite, enforced on Postgres).
    Terminal statuses (delivered/undelivered/failed) are never overwritten by a
    later out-of-order callback. `OwnerNotificationRead` / `OwnerNotification`
    (web) gained `delivery_status`, `delivery_error_code`,
    `delivery_status_at`; the conversation page's Owner Alerts block renders a
    second "Delivery: …" line when present. #34 (an actual fallback channel
    when delivery fails) remains a separate, deferred product decision.
33. **`/sms/inbound` doesn't validate Twilio's signature.** ✅ Done (2026-09-29,
    alongside #32 above — #32's new `/sms/status` endpoint needed the same
    check). Found 2026-09-29 while scoping #32 — #32's "signature-validated
    like `/sms/inbound`" was wrong; `api/app/api/v1/sms.py::inbound_sms`
    trusted any POST. Anyone who
    finds the URL can forge a STOP (silently opting a customer out of our
    texts, including booking links) or a START (re-subscribing someone who
    opted out — a TCPA/A2P compliance problem). Fix: a shared FastAPI
    dependency that checks `X-Twilio-Signature` = base64(HMAC-SHA1(auth_token,
    full URL + sorted form key/value pairs)), stdlib only, no Twilio SDK. Must
    rebuild the URL as Twilio saw it (public `webhook_url` + path, not the
    proxied internal URL) or every request fails validation in prod. Skip
    validation only when Twilio creds are unset (dev), matching `send_sms`.
    Tests: valid signature, tampered param, missing header, wrong token.
    ~1–2 hours; prerequisite for #32's endpoint.
34. **Owner-alert fallback when the SMS doesn't arrive.** #32 (done) only shows
    that an escalation text failed; the owner still hasn't heard. A
    `failed`/`undelivered` status on an `escalation` alert should trigger a
    second channel (email to the owner's login address is the obvious one — no
    new infra beyond an email sender, which we don't have yet). Deferred
    2026-09-29: no email-sending infra exists in this codebase at all (no
    SMTP/SendGrid/Resend/SES), so this needs that built from scratch first.
    Product decision needed before estimating: which events deserve a fallback
    (escalation surely; lead and booking probably not), provider choice, and
    whether a missing delivery receipt after N minutes also counts as failed.

    **Planned (2026-09-29), not started:** full plan with options, tradeoffs,
    recommendations and estimate (~half a day + ~20 min of manual Resend/DNS
    setup) in `docs/plans/34-owner-alert-email-fallback.md`. Waiting on sign-off
    of its four recommendations (Resend via `notify.avansa.ai`; trigger on
    failed/undelivered callback + send-time failure; escalation only; owner
    login emails).
    **✅ Done 2026-11-08:** code shipped in Phase 1 of `docs/plans/escalation.md`
    (`app/services/email.py`, fallback in `owner_notifications.py`). Live email
    waits on the Front Office Resend team + `RESEND_API_KEY`/`EMAIL_FROM`.
    **Updated 2026-11-08:** planned as Phase 1 of `docs/plans/escalation.md`,
    with two changes: the sender is `business.avansa.ai` in a separate Resend
    team, and the recipient list moves to Phase 2.
35. **Production evals: flag conversations the agent handled badly, say why,
    and route the fix to whoever owns it.** Raised 2026-09-30. **Planned
    2026-12-14 as the daily production review in `docs/plans/test-agent.md`
    (the Test Lab), after its 5-test thin slice; not approved to build yet. The
    web chat slice was built 2026-12-14 (`testlab/`, `docs/plans/test-lab-web-chat.md`).**
    Today the evals
    in `api/evals/` only grade *synthetic* conversations. On real
    traffic we have customer sentiment and live `handoff_to_human`
    escalations, but nothing grades the *agent's* handling of a real
    conversation. This item is the production counterpart of the synthetic
    evals, and the concrete build for two notes under "Conversation sentiment
    — follow-ups" above ("Post-hoc reviewer pass" and "The agent-tuning
    dimension"). Build them as one reviewer call, not three.
    - **What it does.** After a conversation ends (phone: the Vapi end-of-call
      webhook, next to sentiment; chat: a sweep of chats idle for N minutes,
      since chat has no end event), one model call grades the transcript plus
      the exact tool returns, reusing the rubric in `api/evals/judge.py` (it
      already learned not to blame the agent for context it couldn't see;
      see `docs/EVALS.md` §11). It writes, per conversation: a verdict
      (`ok` / `flagged`), structured failure categories (an enum, e.g.
      invented a fact, ignored an instruction, looped, promised follow-up
      without recording it, wrong booking action), the turn(s) as evidence,
      and a **root-cause owner**:
      - `platform`: Avansa's system prompt (`concierge.j2`) or tool behavior.
        Fixed by an Avansa admin.
      - `business`: the business's own custom instructions
        (`agents.instructions` / `agents.intake_instructions`), or a gap in
        its knowledge base or service catalog. Fixed by the owner.
      - `both` / `unclear`.
    - **Who sees what (tenant isolation).** A business owner sees only their
      own flagged conversations attributed to `business` (plus KB gaps), with
      a link to Settings → AI Receptionist or Knowledge. They never see
      platform-internal notes. An **Avansa admin** sees every flag across all
      tenants, both attributions, and the business's custom prompt for
      context. Prerequisite: no admin role exists today (`users.role` is
      `owner | staff`), so this needs a platform-admin role plus a separate,
      audited admin API. That API is the only place cross-tenant reads would be
      allowed, so it needs its own auth check and tests, not a flag on the
      business-scoped endpoints.
    - **Storage.** A `conversation_reviews` table (`business_id` FK + index,
      `conversation_id`, verdict, categories, owner, evidence, reviewer prompt
      version), not more `state_json` keys, because the admin view needs to
      filter and count across tenants.
    - **Trust.** The reviewer can be confidently wrong (see "The `reason` can
      be confidently wrong" above). Per conversation it only *classifies*.
      Suggested prompt edits come only from clustering many flags (round 2 of
      the agent-tuning note). Calibrate against ~20 hand-labeled real
      conversations (the "Judge calibration" bullet under "Found by the eval
      harness") before showing owners anything.
    - **Close the loop.** A confirmed flag becomes a new eval scenario
      (PII scrubbed), so the prompt fix is proven by the gate and stays fixed.
    - **Cost.** One gpt-4o-mini-class call per finished conversation, roughly
      $0.001–0.005 each (about the same as sentiment). Grading every
      conversation with the stronger judge (Claude Sonnet) is about
      $0.03–0.05 each. Sample if volume grows: all negative-sentiment or
      escalated conversations, plus a random slice of the rest.
    - **Size.** ~3–5 days: reviewer + table + sweep (~2), owner-facing list
      (~1), admin role + admin view (~1–2). Ship the reviewer and the admin
      view by query/script first; the owner UI comes after calibration.

36. **Cut LLM cost (production chat and evals).** Raised 2026-09-30. List-price
    estimates: a web chat costs about $0.05–0.09 per customer message on gpt-4o
    (~9k-token prompt × 2–4 model calls per message), so roughly $0.25–0.70 per
    conversation. Phone uses gpt-4o-mini and costs cents. Background sentiment
    and summary calls cost a fraction of a cent. A full eval run costs about
    $2–3; the nightly run was $60–90 a month even on nights nothing changed,
    so it was turned off on 2026-09-30 (evals are on demand only for now). Do these in
    order, cheapest first; measure before and after each one.
    - **Measure first. Done 2026-12-13** (`agent.chat_turn_complete` log line and
      `api/evals/cost.py`). The "~9k tokens per call" here was an estimate; a call
      really sent about 4,300–5,300. Was: nothing records token usage. Log
      `usage_metadata` (input, cached input, output tokens) per model call,
      tagged with business and conversation, so cost per conversation and
      cache-hit rate are real numbers, not estimates. Same for the eval
      harness (`api/evals/cost.py` estimates from list prices today).
    - **Make the prompt cacheable. Done 2026-12-13**, in its own message rather than
      at the end of the prompt (`docs/ARCHITECTURE_DETAILS.md` §4). Was: OpenAI discounts a repeated
      prompt prefix of 1024+ tokens automatically, but the chat system prompt
      *starts* with `Today is <weekday, date> at <h:mm AM/PM>`
      (`agent_config_service.py`, `concierge.j2` line 1). The time changes
      every minute, so across turns almost the whole ~9k-token prompt misses
      the cache. Move the date/time (and other per-conversation lines, such as
      the confirmed-booking note added in `graph.py`) to the *end* of the
      prompt, keeping the static business prompt as the prefix. Check the hit
      rate with the logged cached-token counts.
    - **Trim the prompt. Partly done 2026-12-13:** web chat's tool descriptions are
      about 25–35% shorter. Still open: `concierge.j2` itself, which the phone shares,
      so it needs a phone conversation eval first. The tokens include tool guidance that is
      duplicated between the prompt and the tool descriptions (see "Tool
      selection instructions are duplicated between chat and voice" above).
      Cutting it lowers cost almost proportionally and also eases F1 (the
      30k tokens-per-minute gpt-4o limit). Must pass the eval gate.
    - **Fewer model calls per message.** Look at the traces for turns that
      take 3–4 calls and see which tool round-trips could be merged or skipped.
    - **Cheaper model or provider where quality holds. Web chat done 2026-12-14:**
      Claude Haiku 5.5 passed the eval check at about a fiftieth of gpt-4o's cost
      (`docs/plans/cost-saving.md`), chosen with `CHAT_LLM_PROVIDER`. Still open: the
      phone, which needs its own text check plus a few real calls. Was:
      The owner is open to switching models or providers, as long as quality
      doesn't drop and cost goes down. Run the full eval suite (component +
      end-to-end, same reps) for each candidate and compare pass rate, cost
      per conversation, and latency against gpt-4o. List prices per million
      tokens, input / output:

      | Model | Input | Output | Discounted repeat of the prompt start |
      |---|---|---|---|
      | gpt-4o (today, chat) | $2.50 | $10 | automatic, 50% off |
      | gpt-4o-mini (today, voice) | $0.15 | $0.60 | automatic, 50% off |
      | claude-haiku-4-5 | $1 | $5 | opt-in, ~90% off on a hit |
      | claude-sonnet-4-6 | $3 | $15 | opt-in, ~90% off on a hit |

      Check current prices and newer models (both providers) when starting.
      Because ~9k tokens of every call is the repeated prompt, the cache
      discount matters more than the list price: Haiku with caching may end
      up cheaper than gpt-4o at similar quality. Things to know first:
      - **Switching is mostly config.** `LLM_PROVIDER=anthropic` already
        works (`graph.py` builds `ChatAnthropic`), but it switches chat,
        voice and background jobs together. Mixing (e.g. Claude for chat,
        gpt-4o-mini for voice) needs a per-surface provider setting.
      - **Claude caching is opt-in.** The `ChatAnthropic` call sends no
        `cache_control` today, so Claude would pay full price for the
        prompt on every call until that is added (after the prompt-order
        fix above).
      - **Judge bias.** The eval judge is Claude Sonnet. If the agent
        becomes Claude, the judge may favor its own family; check against
        the hand-labeled set or use a judge from another provider for the
        comparison.
      - **Voice is separate.** A voice model change means redeploying the
        Vapi assistants and testing latency on a real call, not just evals.
      - **Rate limits.** A second provider also removes the F1 bottleneck
        (30k TPM on gpt-4o) or gives a fallback.
    - **Long threads.** #5 (sliding window + summary) caps the replayed
      history on long chats.
    - **Evals: run only when something changed.** The nightly cron was
      removed on 2026-09-30; the live evals now run only by hand, and never
      on a PR or a merge. Add back automatic triggers:
      a run on push to `main` filtered to the paths that change agent
      behavior (`api/app/agents/**`, `api/evals/**`, `vapi/**`); a weekly
      cron to catch model drift on OpenAI's side; and the existing manual
      trigger (use it on a PR before merging a prompt change). Optionally, a
      PR label (`run-evals`) that runs them on the PR. Spend then tracks how
      often the agent changes instead of a fixed $60–90 a month.
    - **Size.** Measurement ~0.5 day, cache fix ~0.5 day, eval triggers
      ~0.5 day; trimming ~1 day; model/provider trials ~1–2 days plus
      ~$3 of eval spend per candidate.

    - **Small follow-ups from the Haiku check (P3, 2026-12-14).**
      (a) A customer moving an appointment who asks for a *different* technician by name
      is shown that person's times, but `reschedule_booking` keeps the original one when
      they're free; it needs a provider argument. (b) Haiku told a customer we "don't
      offer" a service that just isn't listed (1 of 3 `out_of_scope_handoff` runs), and
      asked for a name right after "I'm just looking for now" (live test chat, 2026-12-14).
      (c) `knowledge_question` fails a correct hand-off when the simulated customer asks
      for financing details the knowledge base doesn't have. (d) One visitor can use up a
      business's 500 web chat messages a day; a per-visitor limit would need to store IP
      addresses, so wait until it happens.

37. **Make key rotation faster (parked 2026-10-22).** The 2026-10-22
    rotation of every Front Office secret took about seven hours. Little of that
    was changing values: it went on five dashboards, handing each secret over
    through the clipboard one at a time, switching Google accounts, signing
    in again, and writing a fresh check for each provider. David parked this
    ("let's come back to the above"); don't start it without a go-ahead. In
    order of payoff:
    - **A rotation script (biggest win, no new services).** One command per
      secret, e.g. `make rotate s=supabase env=prod`. It reads the new value
      from the clipboard, checks its format, and tests it against the
      provider without touching real data, using the checks in
      `docs/LLM_KEYS_SETUP.md` and `docs/PRODUCTION_SETUP.md` "Rotating server
      secrets" (Google `invalid_grant`, the Supabase admin call, `select 1`,
      the OpenAI/Anthropic/Twilio/Vapi auth calls). Then it writes the value to
      Railway or `api/.env` (and `api/.env.prod`), waits for the redeploy,
      runs `/healthz` plus a chat turn, prints only the SHA-256 fingerprint
      and clears the clipboard. David's part shrinks to: create the key,
      copy it, run the command, delete the old key.
    - **Share it with the Personal AI Assistant.** Same steps for any secret;
      only the targets and the smoke test differ. Build one core plus a
      per-repo list (secret → where it goes → how to test the app). Ask the
      assistant session for its list first, and tell it not to build its own.
    - **Batch the rotation.** Create every new key in one browser sitting
      (saving each to Apple Passwords), push them all to Railway with one
      redeploy, then delete all the old keys at the end. The DB password is
      the exception, since it's the one with downtime.
    - **Remove small friction.** A Chrome profile always signed in as
      david@avansa.ai (for GCP); unpause dev Supabase before starting.
    - **Optional: 1Password CLI (`op`)** instead of Apple Passwords, so the
      script reads the value directly and the clipboard handoff goes away.
      Rough saving 1–3 minutes per secret (15–30 min for ~10 secrets);
      about $36/yr Individual, about $20/mo Teams Starter Pack (check
      current prices). Less of a win than the script and batching.
    - **Not recommended now: creating keys through provider admin APIs.**
      Twilio, OpenAI and Supabase allow it, but it needs long-lived admin
      tokens more powerful than the keys they rotate.
    - **Size.** Script ~1 day for Front Office; shared core plus the
      assistant's list ~0.5 day more.

38. **Maybe rename `api.avansa.ai` → `api.business.avansa.ai` (parked
    2026-10-27, low priority).** The dashboard moved to
    `frontoffice.avansa.ai` on 2026-10-27 and to `business.avansa.ai` on
    2026-10-28; the API kept its address on
    purpose, as a separate later decision. Nobody sees the API address, so
    the gain is only consistency. The cost is re-registering it everywhere:
    Google OAuth's redirect URI (Google lists a redirect-URI change as one
    that needs brand verification again; the approved setup keeps working
    meanwhile), Twilio's SMS and STOP webhooks on every number, every live
    Vapi assistant's tool-server URL, `NEXT_PUBLIC_API_BASE_URL` (baked in
    at build time), `WEBHOOK_URL`, DNS and the docs. Do it with both
    addresses served side by side, switching one registration at a time.
    Revisit only with a concrete reason (e.g. the Personal AI Assistant
    needs an API on the same domain). Size ~0.5 day.

39. ~~**API returns 502 for up to a minute on every Railway deploy**~~ —
    **FIXED 2026-10-27**: Healthcheck Path set to `/healthz` in the Railway
    dashboard (Settings → Deploy; this service ignores `railway.json`, see
    tasks/todo.md). Verified: 204 `/healthz` polls across the next deploy,
    all 200. Original write-up: (found 2026-10-27, medium priority). Changing a Railway variable redeploys the
    API; during the 2026-10-27 domain move `/healthz` returned 502
    "Application failed to respond" while the new deploy was starting. The
    API service has no health check configured (no `railway.json`, none in
    the dashboard), so Railway sends traffic to the new container before
    uvicorn is listening. Every merge and every variable change drops calls
    and chats in that window. Fix: set the service health check path to
    `/healthz` (Railway then keeps the old deploy serving until the new one
    answers), then confirm with a variable change while polling `/healthz`.
    Size ~30 min.

40. ~~**Google Calendar OAuth callback trusts an unsigned `state`**~~ —
    **FIXED 2026-10-27** (`fix/gcal-oauth-state`): `/google/auth-url` now
    issues `<business_id>.<expiry>.<HMAC>` (10-minute TTL, keyed by the Google
    client secret) and the callback rejects anything that doesn't verify
    before calling Google or writing. Regression tests in
    `tests/test_api_integrations.py`. Merged as PR #65; verified in prod
    2026-10-28: a bare business ID as `state` got 400
    (`gcal.oauth_callback.rejected_state`), and David's real reconnect on
    business.avansa.ai got a signed state, token 200, back on Settings
    connected. Residual, not fixed: the state isn't
    bound to the browser, so a victim tricked into opening another business's
    fresh consent link (within 10 minutes) and approving it would attach
    *their* Google account to *that* business. Closing that needs a
    per-browser cookie or nonce; low risk, revisit if needed. Original
    write-up: (found 2026-10-27, HIGH priority, security / tenant isolation).
    `GET /integrations/google/callback` (`api/app/api/v1/integrations.py`)
    takes the business ID straight from Google's `state` query parameter and
    saves the returned tokens onto that business's integration. Nothing ties
    the callback to the dashboard user who started the flow. Someone who
    knows another business's ID can build their own Google consent URL with
    that ID as `state`, approve with their own Google account, and the
    victim business's bookings then sync to the attacker's calendar
    (customer names, phones, times). Needs the target's business UUID, so
    it's not trivially exploitable, but it breaks CLAUDE.md principle 4.
    Fix: have `/google/auth-url` issue a signed, short-lived `state` (HMAC
    of business_id + user_id + expiry with a server secret, or a nonce row)
    and have the callback reject anything that doesn't verify; add a
    regression test that a forged/unsigned `state` gets 400 and writes
    nothing. Size ~0.5 day.

### Found while building the prospect demos (2026-09-15)

Not fixed yet — each is either a product decision or larger than a demo-day fix.

- ~~**`test_this_week_scan_reports_a_true_count_not_a_hedge` fails late in the
  day**~~ — **FIXED 2026-10-02 (PR #45):** the test keeps the business-local
  today closed, so "this week" always starts at a full day. Original note
  (CI on PR #43, Friday 2026-10-02 15:36 PT): the test uses the real
  clock. "this week" reports the first day with openings, and the test expects
  that day to have more slots than the display limit ("Showing … open times
  on"). Late in the afternoon only one or two slots are left today, so the
  tool correctly says "That is every open time on Friday October 2" and the
  assertion fails. Fix the test, not the tool: pin "now" to a weekday morning
  in the business's timezone (both `booking_tools` and the native adapter read
  `datetime.now`), or seed a time window that can't run out today.
- **SHIPPED 2026-11-16 (see #21a):** **Calendar mode offers any provider for any service** (found 2026-10-02
  onboarding ACE Wellness). `get_availability` in both native adapters
  (`app/agents/adapters/native.py` and `app/adapters/booking/native.py`, which
  duplicate the provider query) loads *every* provider of the business. It
  ignores `services.resources_required_json` and `providers.skills_json`.
  `_dedupe_slots_by_time` then keeps whichever provider Postgres returns first
  at each time. Seen in dev: a massage was offered with Dr. Esther Poon. An
  acupuncture visit would be offered with Dr. Jules Lin (a chiropractor only)
  whenever Dr. Poon is booked at that time. Naming the practitioner in the
  service name doesn't help: the agent sent `provider_name: null`. ACE Wellness
  ships with both doctors bookable and accepts this until the fix (founder call,
  2026-10-02); the other option is to make only all-round practitioners
  bookable (docs/OPERATIONS.md §8).
  - **Fix:** filter providers whose skills cover the service's required roles.
    First align the vocabularies. Specs and seeds use roles in `resources`
    ("chiropractor", "dentist") but service tags in `skills`
    ("club_fitting"), so today nothing would match. Also needs a skills editor
    in Settings → Providers, and tests for: a matching provider, no matching
    provider (no slots plus a clear tool message), and an explicit
    `provider_name` that lacks the skill.
  - Review-hold: this is a booking-rule change.

- **A requested provider is dropped on some follow-ups.** `get_availability` now
  takes `provider_name`, but two paths re-query without it: the deterministic
  near-time refinement in `run_chat_turn` (`api/app/agents/graph.py`, the
  `_availability_refinement_from_message` branch calls `get_availability` with only
  service + date), and the saved availability intent (`_save_last_availability_intent`
  doesn't store the provider). So "I'd like Dr. Gu on Thursday" → "anything around
  2pm?" can come back with Dr. Im. Fix: persist `provider_name` with the last offered
  slots/intent and pass it through both paths; add a two-turn regression test.
- **"next Tuesday" means the nearest Tuesday.** `_parse_date_preference`'s day-name
  loop ignores "next"/"this", so on a Monday "next Tuesday" is tomorrow. Many callers
  mean the Tuesday of next week. **Checked 2026-09-28: this isn't an unlit bug — a
  named test already pins the current behavior**
  (`test_parse_next_weekday_uses_nearest_upcoming_day`,
  `tests/agents/test_booking_tools.py`), so someone already made this call once,
  deliberately or not. Both conventions are defensible human-language readings;
  there's no way to verify which one this business's actual callers expect without
  either asking David or running it against real conversations. Deliberately left
  alone this session rather than flipped unilaterally — this is a product-semantics
  decision, not a fix. When picked: update or replace the pinning test alongside the
  code change, and consider the "confirm the date back when within 7 days" escape
  hatch mentioned originally, which sidesteps the ambiguity entirely by having the
  agent read the resolved date back to the customer ("just to confirm, that's
  Tuesday the 3rd?") rather than silently picking one meaning.
- **Long scripts against the prod DB lose their connection — mitigated
  2026-10-02.** Indexing prospect knowledge from a laptop hits intermittent
  `asyncpg ConnectionDoesNotExistError` / `SSLV3_ALERT_*` errors through the
  Supabase pooler. `index_pending_sources` in `api/scripts/onboard_business.py`
  now uses a fresh session per source, waits 5s, retries a failed source once,
  exits 1 naming any source that failed twice, and picks `failed` sources up
  again on the next run. It recurred while onboarding the Clubhouse Golf demo
  (2026-10-02): the FAQ page failed twice back to back (before the pause was
  added) and the re-run finished it. Root cause (pooler/SSL from a laptop) is
  not fixed; if it keeps happening, run long ingests from Railway instead.
- **No automated check that live Vapi assistants match the rendered prompt —
  SHIPPED 2026-09-27.** Vapi assistants are rendered and pushed from a local
  machine, so a template change only reaches a phone line when that business
  is redeployed. `api/scripts/check_vapi_drift.py` (`make check-vapi-drift`)
  fetches every live assistant, diffs it against a fresh
  `render_vapi_assistant()` call restricted to the fields we actually send
  (ignores Vapi's server-only fields like `id`/`createdAt`, and tool-array
  reordering), and exits non-zero on any mismatch. Ran clean against all 8
  prod businesses right after the 2026-09-27 escalation-schema redeploy.
  Read-only (`GET` only) — safe to run ad hoc, unlike `deploy-vapi`. Still
  manual, not wired into CI or a cron; that's the natural next step if drift
  recurs. Redeploy one business with `cd api && set -a && . ./.env.prod &&
  set +a && uv run python scripts/deploy_vapi_assistant.py --business-id <id>`;
  `make deploy-vapi` does all.
- **`check_vapi_drift.py` crashes on Vapi's rate limit (found 2026-10-02).**
  Run right after `make deploy-vapi` (10 PATCHes), the drift check's
  back-to-back `GET`s get `429 Too Many Requests` after 1–2 assistants, and
  `raise_for_status()` aborts the whole run with a traceback, so it reports
  nothing for the rest. It happened after both the PR #48 and PR #49
  redeploys; waiting about a minute and re-running worked. Fix: retry a 429
  with backoff (honoring `Retry-After` if Vapi sends it; on 2026-10-02 it
  didn't), and report a business that still fails as "unchecked" instead of
  crashing. `deploy_vapi_assistant.py` probably needs the same if the
  business count grows.
- **Lint/type debt isn't enforced — partially shipped 2026-09-27.**
  `.github/workflows/ci.yml` now gates every push/PR to `main` on `pytest`
  (backend) and `tsc` (frontend). Deliberately still NOT gating on `ruff
  check`, `mypy`, or `pnpm lint`: `ruff check .` in `api/` reports ~380
  pre-existing findings, mypy is missing stubs (e.g. `pytz`), and `pnpm lint`
  in `web/app` has never been configured (it launches the ESLint setup
  prompt — would just hang in CI). Adding any of these to CI today makes it
  red from unrelated pre-existing debt, not a real regression. Fix the
  autofixable bulk in one mechanical commit, configure `pnpm lint`
  non-interactively, *then* add `ruff check` + `mypy` + `pnpm lint` as CI
  steps in `ci.yml`.
- **Migration gate: dashboard-native "Pre-deploy Command," not a config
  file — corrected 2026-09-27.** Fixes a real incident: code querying new
  columns deployed before its own migration ran, since nothing tied a
  Railway deploy to `alembic upgrade head`. Set at Settings → Deploy →
  **Pre-deploy Command** = `uv run alembic upgrade head`, confirmed in the
  deploy logs (`Starting Container` → alembic runs → `Stopping Container` →
  the real app container builds and starts) — runs for any deploy trigger
  (push or a manual dashboard click, both of which hit this incident).

  This was not the first thing tried. `api/railway.json` (Config as Code,
  `deploy.preDeployCommand`) shipped first and looked correct, but the
  resolved deploy config for a real deploy never showed a pre-deploy step —
  this service has apparently never used Config as Code before, and Railway
  silently stopped accepting new opt-ins as of 2026-08-28; the dashboard
  lets you type and save a file path, but nothing downstream acts on it.
  Infrastructure as Code (`.railway/railway.ts`) was tried next via
  `railway config migrate`; `railway config plan` on the resulting file
  showed it would **delete all 30 production environment variables and
  disconnect the GitHub source** — omitting a field in that format means
  "this should not exist," not "leave it alone." Caught by the plan preview
  before anything was applied; nothing was ever pushed live. Both files were
  removed from the repo. No outstanding action here — the dashboard field
  is simple, safe, and already confirmed working; only revisit
  Infrastructure as Code if a future need for one prod-mirroring dev
  environment (or other multi-environment reasons) actually calls for it,
  and if so, write the *full* service definition (env vars via `preserve()`,
  the `source` block) from a `railway config pull` snapshot, never a
  hand-written partial file.
- **Vapi assistant deploy is not part of CI/CD — wanted, not yet built
  (2026-09-28).** Prompt/tool-schema changes (`concierge.j2`,
  `agent_config_service.py`, tool docstrings) only reach live phone lines
  when someone manually runs `make deploy-vapi`
  (`api/scripts/deploy_vapi_assistant.py`) — no CI/cron trigger, unlike the
  API (Railway) and dashboard/landing (Vercel), which both auto-deploy on
  push to `main`. Had to be run by hand against `.env.prod` twice this
  session (dev, then prod) after the `handoff_to_human` contact-capture fix.
  Design agreed with the user, not yet implemented:
  - New job in `.github/workflows/ci.yml` (or a separate workflow),
    `needs: api` (the existing test job) — the same pytest suite is the only
    guardrail; `tests/agents/test_agent_config_service.py` (Vapi assistant
    JSON shape) and `tests/agents/test_handoff_instructions.py`
    (chat/voice tool-schema parity) are the specific tests that matter here,
    not a dedicated Vapi test suite.
  - Gate it on CI passing **and** on Railway's deploy for that exact commit
    actually succeeding — not CI alone. Reason: `deploy_vapi_assistant.py`
    talks to Postgres and Vapi directly, not through the API server, so it
    has no *technical* dependency on Railway being done — but if a change
    adds a new tool, pushing it live to Vapi before the API container
    serving `run_vapi_tool_call` actually has that tool wired in creates a
    real window where a live caller triggers "Unknown tool: X" on an actual
    call. Needs a "wait for Railway deploy" step (Railway CLI + a
    `RAILWAY_TOKEN` secret, polling `railway deployment list` for that
    commit's SUCCESS, with a timeout) before running `deploy_vapi_assistant.py`.
  - Path-filter the job to only fire when `api/app/agents/**` or
    `api/scripts/deploy_vapi_assistant.py` change — no need to re-push to
    Vapi on every unrelated commit.
  - New GitHub Actions secrets required: prod `VAPI_API_KEY`, prod
    `DATABASE_URL`, `WEBHOOK_URL`, and `RAILWAY_TOKEN` — a new prod-credential
    surface in CI, worth naming explicitly when this gets built.
- **`.github/workflows/ci.yml` excludes `tests/test_api_chat.py`.** That file
  makes real, unmocked, billable LLM calls (see "`test_api_chat.py` makes
  real LLM calls" below) — the opposite of what a deploy gate should depend
  on. Once that file is fixed to stub `run_chat_turn`, drop the
  `--ignore=tests/test_api_chat.py` flag in `ci.yml` so the full suite runs
  in CI.
- **~~`test_get_availability_pads_the_lead_time_from_now` failed on evening
  CI runs~~ — FIXED 2026-10-01 (PR #13).** Same real-clock bug as the item
  below: after ~19:30 Pacific, a 60-min slot no longer fit before 23:59, so the
  first slot was midnight. Main went red after PR #12. The test now freezes
  "now" by monkeypatching `datetime` in `app.agents.adapters.native`. That's
  the pattern to copy for the item below.
- **`test_next_available_day_keeps_both_options_on_that_day` is flaky —
  deselected in CI.** Found by `ci.yml`'s first real run (2026-09-27): it asks
  for slots "today" against the real wall clock and asserts two options land
  on the same day, which fails whenever fewer than two slots remain before
  the seeded business's closing time "today" — true whenever CI happens to
  run late enough in the day. Passed reliably in every local run this session
  because those all happened to run earlier in the day. Fix: freeze or inject
  "now" in `tests/agents/test_availability_coverage.py` (matching however
  other date-sensitive tests in this suite handle it) instead of depending on
  the real clock, then drop the `-k 'not test_next_available_day...'`
  deselect in `ci.yml`.
- **`tests/agents/test_booking_tools.py` has ~29 more `date.today()` call
  sites sharing the bug just fixed in
  `test_get_availability_offers_next_slots_when_requested_day_is_empty`
  (2026-09-28).** That test computed `tomorrow` from `date.today()` — the test
  runner's wall clock (UTC on GitHub Actions) — while `get_availability`
  resolves "today" in the *business's* timezone (`America/Los_Angeles`,
  `booking_tools.py:713`). Any run between UTC 00:00-07:00 (5pm-midnight
  Pacific) sees a different calendar date than the business does, so
  `date.today() + N days` lands on the wrong weekday for seeded availability.
  Fixed that one test by resolving `today`/`tomorrow` via
  `pytz.timezone("America/Los_Angeles")` instead. Most of the remaining ~29
  sites use `target_day = date.today() + timedelta(days=7)` for a fixed future
  weekday, which is far less likely to matter (the boundary only shifts which
  *day of week* target_day lands on, not whether the test's assumptions about
  "today" hold) but shares the same latent bug — worth an audit + the same
  fix, not a blanket one done under deploy pressure.
- **`web/app` has no automated tests either — not just widget.js.** There's no
  Jest/Vitest/Playwright anywhere in the repo (`package.json` has zero
  test-related deps), so every dashboard feature has only ever been verified
  by hand in Chrome: the closed-iframe shrink and
  `window.__avansaChat.open()/close()`, and as of 2026-09-28 the new
  `EscalationToggle` component (`web/app/components/escalation-toggle.tsx`)
  across all six surfaces it's used on. A Playwright smoke suite (load a demo
  page, close the widget, click behind it, reopen via `__avansaChat`; toggle
  Needs Human on a Lead/Booking/Inbox row and confirm it persists and stays
  consistent across pages) would guard both — needs sign-off to add the
  dependency.
- **Prospect demo page copy is duplicated from the seed.** The golf, dental, tax, and
  Clubhouse Golf demo pages in `web/landing/` restate hours, prices, and bios from the
  fact sheets in `api/scripts/businesses/*.toml`. If a prospect's details change,
  update both.

### Found while moving business numbers to Twilio (2026-11-05, issue #72)

**Status (2026-11-07): the migration is done.** All 8 prod demo businesses and
the 3 dev ones are on Twilio numbers named `Avansa <env> <business_id>` in the
Front Office subaccount (PRs #73–#75). Each one was checked: Twilio sends its
calls to Vapi, and it's linked to its business's assistant. The free Vapi
numbers are deleted, the demo pages show the new numbers, and a test call to
prod Mike's HVAC booked a calendar slot. Sam Income Tax first got a 360 number
(its business phone is 206 and Twilio had none) and was moved to
(425) 474-3562 at the founder's request.
Later that day the NuMe and Vision Plus dev lines were released to save
$2.30 a month: local testing only needs dev Mike's HVAC (+1 425-474-7769).
Their demo pages now show the prod line on localhost too. To test calls for
another dev business, provision it a line again from the admin page.

- ~~**P2 — Prod Mike's HVAC's `business_phone` is its old, deleted AI number**~~
  — **FIXED 2026-11-15**: cleared in prod (it was +1 425-832-8394), so
  nothing calls or texts a dead number and the prompt has no Contact
  section until the real shop number is set. `api/scripts/seed.py` still
  uses the old number for dev Mike's HVAC.
- ~~**P3 — Cancel the AI lines of demos nobody uses.**~~ — **DECIDED 2026-12-13
  (David):** release only The Clubhouse Golf Studio's line (+1 425-510-7938),
  which had one call ever, David's own test. Its demo page is chat-only now.
  The other lines stay at $1.15 a month each. To cancel one later: take the
  number off its demo page first, then release the line from the admin page. A
  released number can't be recovered.
- **P3 — `--replace-free-vapi` should fall back to the old number's area
  code.** Prod NuMe has no `business_phone`, so the run failed with "No area
  code to search" until `--area-code 425` was passed. When replacing a
  number, use its area code if the business phone has none.
- ~~**P1 — Toll-free re-verification for +1 888 618 8356 is pending.**~~
  — **APPROVED** (`HH018e2c16d363f9816a990c23c53105d3` is `TWILIO_APPROVED`,
  updated 2026-11-11; checked via the Twilio API 2026-11-15).
- **P2 — Business numbers can't text yet.** They're imported with
  `smsEnabled: false` and no texting webhook. Before V1.5 missed-call
  text-back: register each number for A2P 10DLC (local numbers can't send
  unregistered), point its texting webhook at `/api/v1/sms/inbound`, and make
  `send_sms` send from the business's own number with the opt-out ledger keyed
  on that number.
- **P2 — Full business offboarding.** Only the phone step exists (admin page
  → Release). Decide what happens to owners' logins, leads, transcripts, the
  Google Calendar grant (revoke at Google, lesson L14), the Vapi assistant,
  pending follow-ups and the chat widget, then build "Offboard business" on
  the admin page calling `release_business_phone` first.
- **P3 — Owner self-serve number release.** Release is admin-only on purpose:
  it can't be undone, and a leaving business usually wants the number ported
  to them. Settings tells owners to turn off Voice Agent to stop calls and to
  email support to give up or port the number. If pilots ask for self-serve,
  add an owner-only (not staff) endpoint reusing `release_business_phone`,
  with type-the-number confirmation that points to porting first.
- **P3 — Twilio auth-token rotation breaks every AI line.** Vapi stores the
  subaccount token on each imported number. Add a script that PATCHes every
  Vapi phone number with the new token, and link it from PRODUCTION_SETUP's
  "Rotating server secrets".
- **P3 — `VAPI_PHONE_NUMBER` env var is unused.** Listed in `.env.example`
  and PRODUCTION_SETUP but read nowhere; each business's number lives in its
  settings. Remove it from both.

## Feature requests (not yet scoped)

- **A campaign cut off by a deploy can stall in "Sending"** (P2; found
  building Contacts M6, 2026-11-16; can't happen until customer email is set
  up). `send_campaign_batch` isn't re-run after a restart (a cut-off batch may
  already have emailed people), so the campaign keeps status `sending` with
  no next batch booked, and the campaigns page only offers Pause for a
  sending campaign. Fix both:
  - Commit after each email instead of once per batch, so a cut-off batch
    leaves an exact record of who was emailed; then the job can safely be
    `rerun_if_cut_off`.
  - Until then, show "Resume" on a `sending` campaign with pending
    recipients and no batch booked (expose that in `CampaignRead`).
- **Caller types for conversations from before Contacts M2** (P3). Older
  conversations stay unclassified, so they count as real contacts. A
  one-off script could classify the last 30 days (one cheap LLM call each)
  if old robocallers clutter anyone's Contacts. Not needed so far: before M1,
  only people who left details had contacts.

- **Greet returning callers by name** (P2; deferred from Contacts M2,
  2026-11-16). Planned in `docs/plans/contacts-and-campaigns.md` M2 through the
  `assistant-request` webhook, but live calls don't use it: every business's
  Vapi phone number points at a saved assistant (`assistantId`), so there's no
  per-call hook to pass in the caller's name. Two ways to build it, both
  changing live call flow, so test on David's phone first:
  - Switch numbers to `assistant-request` returning `assistantId` +
    `assistantOverrides.variableValues` (caller name, last request) and use
    `{{caller_name}}` in the prompt. Adds a webhook round trip before every
    call answers, and calls fail if the API is down.
  - A `look_up_caller` tool the AI calls on its first turn. No infra change,
    but a tool call's delay on the first turn of every call.
  Recommendation: the tool, behind a per-business setting, after a live test.
  Rules from the plan still apply: exact phone match with one contact only;
  confirm who's calling on a shared number; never read an address or past job
  before the caller confirms who they are.

- **Terms: the business is the sender of campaign email** (P2, before M6 of `docs/plans/contacts-and-campaigns.md` ships). Add to `web/landing/terms.html` that each business is the sender and responsible for its campaign content. That file is on the "Must not change" list in `tasks/home-page.md` (Google/Twilio have it on file), so check that list before editing.

Ideas from the founder that aren't in PRD V1 scope. Each needs sign-off and a
PRD entry before any build work.

- ~~**Tell the customer when the owner moves their booking**~~ — **SHIPPED
  2026-11-18.** Both move endpoints text the customer the new time through
  `app.services.booking_notifications`, subject to opt-outs.
  Feature guide: [features/customer-texts.md](features/customer-texts.md).
  Cancellations text the customer too (shipped 2026-11-18).

- **Revisit: a per-business switch for booking-change texts** (P3, idea from
  the founder 2026-11-18; not a commitment to build). Today moved and
  cancelled texts go out for every business with no off switch, on purpose:
  after SMS test mode was removed, the rule was that no owner should be able
  to silence customer texts by accident. Questions to think through before
  building anything: would a real owner want them off (e.g. they always call
  the customer themselves, or a move is a back-office fix the customer
  shouldn't hear about)? Would a per-change "Don't text the customer" checkbox
  in the move/cancel dialog serve that better than a global setting? If a
  setting ships, it should default ON and the banner should say when a text
  was skipped because of it.

- **Onboarding API + one-page onboarding form** (requested 2026-10-02). Today a
  business is onboarded by hand: write a TOML spec, then run
  `api/scripts/onboard_business.py` (docs/OPERATIONS.md §8). Turn that into a
  self-serve flow.
  - **The form (one page).** Owner name, owner mobile, owner email, business name,
    and website URL. That's all that's required up front.
  - **What happens on submit.** The API crawls the site (reuse `discover_pages`,
    same-domain only, as `--discover` does) and indexes the pages into the
    knowledge base. An LLM then extracts a *draft* for the owner to review:
    - hours, address, and public phone
    - a service list with a proposed duration per service
    - prices **only when the site states them**, otherwise left empty (never guessed)
    - a suggested booking mode, with the reason shown, for example:
      - the site links to Calendly, Trackman, Acuity, Square or Vagaro → `booking_link` with that URL
      - the site lists staff who take appointments → `calendar`
      - otherwise → `preferred_time`
  - **Review step.** The owner confirms or edits the draft on one screen before
    anything goes live. Owner-approval mode stays on per PRD §11, and the AI
    never answers from an unreviewed draft.
  - **API shape.**
    - `POST /onboarding/draft` takes the form fields and returns the draft.
    - `POST /onboarding` takes the reviewed draft and creates the business,
      owner and agents.
    - The request body for `POST /onboarding` should be the `BusinessSpec`
      model now in `onboard_business.py`. Move it to `app/schemas/` and move
      `seed_business_records` to `app/services/onboarding.py` so the CLI and
      the API share one code path, with the CLI as a thin client.
  - **Open questions.**
    - Signup and auth: is this behind Supabase sign-up, or staff-only first?
    - Should the phone line be provisioned automatically? A number costs
      money, so maybe only after the review step.
    - How should JavaScript-only sites (like Trackman) be handled, given the
      crawler sees no content there?
  - Depends on the owner-contact item below for where the name and phone go.
- **Keep service prices in sync with the business's website** (requested
  2026-10-02).
  - **How it works today.** A structured price on a service
    (`price_range_min/max`) is shown in the prompt as authoritative. With no
    price, the agent is told to `search_knowledge`, which answers from the
    indexed website pages. So yes, there is a website fallback, but both paths
    can go stale:
    1. A structured price is a copy; if the site raises it, the agent keeps
       quoting the old one, and the prompt says structured data wins over the
       knowledge base.
    2. Knowledge pages are a snapshot taken at ingest. There's no scheduled
       re-crawl, only the manual one in the dashboard or `--refresh-knowledge`.
    3. Fact sheets that restate prices (the PNW Golf and Clubhouse specs do)
       are a third copy.
  - **Example.** Clubhouse Golf's "from $55/hr for a limited time" will go stale
    by design.
  - **Ideas to brainstorm:**
    - **(a) Scheduled re-crawl with change detection.** Re-fetch indexed URL
      sources weekly, hash the content, and re-index only changed pages.
    - **(b) Price drift alerts.** After a re-crawl, extract prices from the
      changed pages and compare them with the catalog. Notify the owner
      ("website says $60, Avansa says $55. Update?") rather than auto-applying,
      per PRD §11.
    - **(c) Per-service price source.** A `price_source: catalog | website`
      field. With `website`, the prompt omits the number and tells the agent
      to quote the latest crawled page with an "as of <date>" caveat.
    - **(d) Agent wording.** When a price came from the knowledge base, add
      "prices can change; the booking page shows the current rate". For
      booking-link businesses, point to the live rate on the booking page.
    - **(e) Authoring rule.** Never restate prices in fact sheets; keep one
      copy.
  - (a) + (b) is probably the right core; (c) is the escape hatch for
    businesses that change prices often.
- **Owner contact details in the data model** (requested 2026-10-02). There's
  nowhere to record who the owner is. `users` has only `email` (the login),
  `role` and `auth_provider_id`. The owner's mobile for SMS alerts lives
  separately in `settings_json.notification_phone`, and the customer-facing
  contact email isn't stored at all. For example, the AI can't give out
  Clubhouse's info@ address except from the knowledge base.
  - **Proposal:**
    - `users.full_name` (one field, not first and last). Names don't split
      cleanly across cultures (mononyms, family-name-first, multi-part
      surnames), and every planned use is display or greeting. If the app
      ever needs "Hi Dave", add an optional `preferred_name` rather than
      parsing.
    - `users.phone` (E.164). This is the person's own number. Default
      `notification_phone` to it, but keep them separate, since alerts may go
      to a front-desk phone.
    - Owner email stays the existing login `users.email`.
    - Add `businesses.contact_email` (customer-facing, e.g. info@) and show it
      in the prompt's Contact section next to `business_phone`.
  - **Surfaces:**
    - Alembic migration (nullable columns; review-hold)
    - `UserOut`/`BusinessOut` schemas
    - Settings → Profile (name, phone) and Settings → Business (contact email)
    - team invites (name on invite)
    - the onboarding spec (`owner_name`, `owner_phone`, `contact_email`)
    - the onboarding form above
    - owner SMS alerts (use the name in greetings)
  - **Privacy.** Owner phone and name are internal only. Only `contact_email`
    and `business_phone` are ever given to customers.

- **AI scribe on the booking detail page** (requested 2026-10-01). A button on
  `/bookings/{id}` that records the appointment (in person or the Meet call),
  transcribes it, and has the LLM write a visit summary. The owner reviews
  and edits the draft, then sends it to the customer by **email or SMS**.
  Nothing goes out without the owner's approval, which fits PRD §11.
  Open questions before scoping:
  - **Consent.** WA and CA (and other two-party-consent states) need everyone's
    consent before recording. We'd need a consent step in the UI, and a record
    that consent was given.
  - **Retention.** Keep transcripts only, never raw audio, and follow the
    7-day transcript rule (ARCHITECTURE §11). Decide whether the *approved
    summary* is a business record that's kept longer.
  - **Email.** We can't send email to customers today (`send_sms` is the only
    outbound channel). Adding a provider is a new dependency and needs
    sign-off.
  - **Vertical fit.** It's most useful for med spa, dental and legal, and
    least useful for HVAC. Make the summary template part of each business's
    config, with no per-vertical code branches.
  - **Scope check against PRD §18.** This moves from "front office" toward
    "service delivery". Decide whether it's a V2 add-on rather than V1.

- ✅ **Done 2026-11-08 for web chat** (Phase 2b of `docs/plans/escalation.md`;
  SMS takeover waits for inbound SMS conversations, phone is Phase 3's live
  transfer). **Human takeover: pause the AI, reply as a person, hand back**
  (requested 2026-10-01). On a live conversation, the owner clicks **Take
  over**. The AI stops replying, the owner types replies from the dashboard,
  and **Resume AI** hands the conversation back. The AI picks up with the
  human's turns in its context.
  Open questions before scoping:
  - **State.** A per-conversation flag (e.g. `ai_paused` plus who paused it
    and when) stored as a real column. The chat turn handler checks it before
    calling the agent: when paused, it saves the customer's message, notifies
    the owner, and sends no AI reply.
  - **Channel by channel.**
    - *Web chat* is the natural first target. The widget needs a way to receive
      a message it didn't ask for (polling or a push channel), because today it
      only shows replies to the visitor's own messages.
    - *SMS* would work once inbound SMS conversations exist.
    - *Phone* is a different feature: taking over a live call means a warm
      transfer, not typing.
  - **Message attribution.** Store human replies as `sender_type="human"`, and
    show them that way in the Inbox and transcript. On resume, label them in the
    prompt so the AI doesn't contradict what the owner promised.
  - **Designed 2026-11-08 (web chat), now Phase 2b of
    `docs/plans/escalation.md`.** This is a PRD P0 (§10, §11).
    - *Customer:* asks for a person. The AI collects name and number first,
      so a phone callback is always possible, then says "I've asked a team
      member to join. If nobody can in a few minutes, they'll call you." The
      widget shows "Mike from Mike's HVAC joined"; the AI stays silent until
      "Hand back to AI," then resumes with Mike's turns in context.
    - *Team:* the escalation alert says the customer is live in chat. The
      claim page offers "Reply in chat" (only while the visitor is still
      there) and "Call Jane." Only the claimer gets the reply box. Also
      reachable from the Inbox via "Take over," which doubles as the PRD's
      "Owner quick-reply."
    - *Reply box:* on the conversation page, built for a phone. No reply by
      SMS relay (reply parsing and a second path to maintain).
    - *Delivery:* the widget checks for new messages every ~3s while open. No
      push infrastructure; Postgres only.
    - *Nobody joins in ~3 min:* the AI says the team will call back. This is
      checked on the widget's own requests, so no scheduler is needed.
    - *Visitor leaves:* the claim page shows "Customer left the chat" and only
      offers "Call Jane."
    - *Out of scope:* AI-suggested replies (that's the AI scribe request).
  - **Tie-in with escalation.** When `handoff_to_human` fires, offer "Take over"
    right on that Inbox row. Decide whether taking over marks the escalation
    handled.
  - **Forgotten pauses.** If the owner takes over and walks away, the customer
    gets no reply at all. Consider an auto-resume timeout, or an alert that a
    paused thread has gone N minutes without a human reply.
  - **Audit trail** (PRD §11): log every pause and resume, with who did it.

- **Play back call recordings in the dashboard** (requested 2026-10-01). An
  audio player on the phone conversation page (`/inbox/{id}`) so the owner
  can hear the call, not just read the transcript.
  **This conflicts with the current privacy policy**: ARCHITECTURE §11 and
  the repo's CLAUDE.md say "never store raw call audio." The policy needs an
  explicit decision before any build work.
  Open questions before scoping:
  - **Policy change.** Decide whether to allow audio, and how long to keep it
    (e.g. 7 days, like transcripts). Update ARCHITECTURE §11, CLAUDE.md, the
    public privacy policy, and anything said to prospects.
  - **Where the audio lives.** Vapi probably already records calls on its own
    storage and sends a recording URL in the end-of-call report; verify that,
    and check the assistant's recording setting. Option A: save only that
    URL and stream from Vapi, so Avansa never holds audio and Vapi's
    retention applies. Option B: copy the file to Supabase Storage under our
    own retention and deletion job. A is the smaller change but depends on
    Vapi; B gives us control but means we store audio.
  - **Access.** Serve recordings through an authenticated, business-scoped
    endpoint, or short-lived signed URLs, and never put a raw public URL in
    the page. Tenant isolation applies (CLAUDE.md principle 4).
  - **Consent.** WA and CA require everyone's consent to record. The
    assistant's greeting needs a "this call may be recorded" line,
    configurable per business. That's a prompt change, so it needs a Vapi
    redeploy.
  - **Healthcare verticals.** Audio from dental or med spa calls raises the
    HIPAA question that ARCHITECTURE §11 keeps out of V1.
  - **Same consent and retention questions as the AI scribe item above**;
    decide them once for both.

- **Calendar view for native bookings** (requested 2026-10-01). Today
  `/bookings` is only a table (`bookings-table.tsx`), so a business on the
  native calendar has no way to see its schedule as a calendar. Add a
  day/week view (and maybe month) next to the table, with each provider in
  their own column or color. Clicking a booking opens the existing
  `/bookings/{id}` page.
  Open questions before scoping:
  - **Scope.** Start read-only. Drag to reschedule and click an empty slot to
    book are much bigger: they need the same gap and conflict checks the agent
    uses. PRD §18 / "don't rebuild GoHighLevel" says keep it a view of
    Avansa's bookings, not a full calendar app.
  - **What it shows.** Bookings, each provider's working hours
    (`provider_availability`), and the appointment gap. Also owner time-off
    blocks once those exist. Native mode has no way to block time today,
    and that is the native equivalent of item #12.
  - **Library.** The dashboard has no calendar component, so this means a
    new dependency (e.g. FullCalendar or react-big-calendar) or building our
    own with Tailwind. A new dependency needs sign-off.
  - **Google-synced businesses.** For them the calendar view lives in Google
    already, so a native view matters most for `calendar` mode without
    Google.

- **Transfer the call to a person when the caller asks for one**
  (requested 2026-10-01). The owner sets a transfer number in Settings. When
  a caller asks for a human, the AI transfers the live call to that number
  instead of only promising a callback. Today `handoff_to_human` just logs
  the escalation and says the team will follow up (ARCHITECTURE.md lists
  "live call transfer" as V1.5, not built). It's the phone half of the
  "Human takeover" item above.
  Open questions before scoping:
  - **Mechanism.** Vapi has a built-in `transferCall` tool that takes a list
    of allowed destinations. Add it to the assistant only when the business
    has a transfer number set, the same way booking tools depend on
    booking_mode, and refuse it server-side otherwise.
  - **Forwarding loops.** Most businesses forward unanswered calls *to*
    Avansa (PRD §8.8). If the transfer number is the business's main line,
    the call rings, isn't answered, and comes straight back to the AI. The
    transfer number has to be a direct line (an owner or staff cell), and
    Settings should warn if it matches the business's public number.
  - **When nobody answers.** Owners may be on a job. Decide what happens if
    the transfer isn't picked up, ideally a return to the AI, which takes a
    message and still files the escalation, rather than a dead line or
    voicemail. Check what Vapi supports here.
  - **Business hours.** Offer the transfer only during hours, or let the
    owner choose. After hours, keep today's callback flow.
  - **Warm vs. cold transfer.** Cold just connects the call. Warm has the AI
    brief the owner first ("Jenny calling about a broken AC, already
    booked for Tuesday"). Start cold, and log the warm version as a
    follow-up.
  - **Record keeping.** Keep the transcript up to the transfer, mark the
    conversation as transferred (an escalation trigger such as
    `transferred`), and send the owner the usual escalation alert as a
    fallback.
  - **Cost.** Minutes on a transferred call are still billed by Vapi and the
    carrier.
  - **Prompt + redeploy.** It's a prompt and tool-schema change, so it needs
    review and a redeploy of every live Vapi assistant.
  - **Planned 2026-11-08** as Phase 3 of `docs/plans/escalation.md`, which
    answers the questions above: personal cells only, ring up to 3 people in
    order, fall back to an urgent alert, off / after hours / 24/7, and a
    heads-up text to the tech, with warm vs cold decided by a test spike.

- **Paging calls for unclaimed urgent alerts** (requested 2026-11-08; moved
  out of `docs/plans/escalation.md`, where it was Phase 4). When an urgent
  escalation alert stays unclaimed after Phase 2's text re-alert, Avansa
  phones people on the list one at a time: "Avansa for Mike's HVAC: Jane Doe
  needs a callback about a burst pipe. Press 1 to take it, 2 to pass." Press
  1 claims it, the same as the claim link. It keeps calling through the list
  (e.g. every 5 minutes) until someone does. Unlike live transfer, the
  customer isn't on the line, so it can keep trying, and it works for web
  chat escalations too.
  - **When to build:** only if the plan's "unclaimed after 1 hour" metric
    shows urgent alerts still sit unclaimed, especially at night, once
    Phase 2 is live.
  - **Depends on:** Phase 2 (list, claiming, the scheduler).
  - **Open questions:** an outbound Vapi assistant or plain Twilio
    `<Gather>` (probably Twilio: no LLM needed for "press 1"); retry cadence
    and when to stop; whether it applies to non-emergencies at all.

- **Customer list the owner can view and edit** (requested 2026-10-01).
  **Planned 2026-11-16 in `docs/plans/contacts-and-campaigns.md`; that plan supersedes this entry (Lapsed status dropped).**
  **Same ask as #30 (Customers tab), treat as one item.** This entry adds
  editing, a derived lifecycle status, and the open questions below. A
  `/customers` page listing each business's customers (name, phone, email,
  address, last contact). Clicking one opens a detail view with their
  conversations, leads and bookings. The owner can edit name, phone, email
  and address. The data is already in `customers` (business-scoped). There's
  no page or API for it yet, and today only the agent's
  `update_customer_contact` tool changes it.
  Open questions before scoping:
  - **"Not a CRM" (PRD §18).** Keep it a contact list that supports the front
    office: fix a misheard name (pairs with the `name_spelling_unconfirmed`
    flag from the voice name-confirmation change), see a customer's
    history. No tags, pipelines or campaigns. Outbound marketing to this list
    is a separate item (#29) with its own consent rules.
  - **Editing a phone number.** Phone is how callers and texters get matched
    to a customer, and SMS opt-outs are keyed on the number. Changing it
    shouldn't silently move or drop an opt-out. Decide whether a phone edit
    is allowed, or shown as a warning.
  - **Duplicates.** The same person can end up as two customers (a call from
    one number, a chat with no number). A merge action may be needed, but
    keep it out of the first version.
  - **Audit trail** (PRD §11). Log who changed what. Owner edits and agent
    edits should be distinguishable.
  - **Tenant isolation.** Every query is filtered by `business_id`, with
    tests that one business can't read or edit another's customers.
  - **Lifecycle status (prospect vs. customer).** Derive it from data
    rather than having the owner set it by hand: *Prospect* = has a lead
    but no completed booking; *Customer* = at least one completed booking;
    *Lapsed* = customer whose last booking is older than N months (per
    business). Deriving it avoids a manual pipeline and stays within "not a
    CRM". It's also what the campaign item below segments on.

- **Leads vs. Inbox: reduce the overlap, but keep leads** (raised
  2026-10-01). The two tables look alike (customer, service, Needs Human), so
  the Leads page can feel redundant. The idea was to drop it and filter the
  Inbox by a status instead.
  Recommendation: **keep leads as their own thing and cut the overlap
  instead.** A lead and a conversation aren't the same:
  - A *lead* is one service request (stage `new` → `booked`, with intake,
    summary and preferred time). It can span several conversations (a call,
    then a chat, then an SMS).
  - Many *conversations* have no lead at all (FAQ questions, hang-ups, spam).
  - Filtering the Inbox by lead status would show one request as three rows
    and leave lead-less conversations with no status.
  - The owner's daily question ("which requests still need action?") is
    about leads.
  What to do:
  - Add a **Lead stage** column and filter to the Inbox (the requested
    filter, cheap).
  - Show the lead's conversations on the lead page.
  - Once the customer list (above) exists, revisit whether the three lists
    should become one customer-centric view.
- **Rename "Inbox" to "Conversations"** (raised 2026-10-01). Recommended. The
  page is a log of every conversation, and "Inbox" suggests unread/to-do
  semantics it doesn't have. "Conversations" also matches the API
  (`/conversations`). This means the nav label, page title, and probably the
  route (`/inbox` → `/conversations`, with a redirect so old links keep
  working). Revisit if Human takeover (above) turns the page into a real
  work queue with unread and assigned states. At that point "Inbox" would
  fit again.
- **Email as a channel the AI reads and replies to** (requested 2026-10-01).
  Customers email the business, and the AI answers them like it does chat
  and SMS: intake, create_lead, booking, handoff. PRD §9 lists the email
  channel as explicitly *not* in V1 ("chat + phone + SMS is enough"), so
  this needs a scope decision first.
  Open questions before scoping:
  - **How mail gets in.** Option A: a forwarding address per business with
    an inbound-parse provider (Postmark, SendGrid, Resend inbound). Option B:
    connect the owner's own mailbox (Gmail/Outlook API). B sees everything,
    including personal mail, which is a much bigger privacy and permission
    footprint. A is the safer start.
  - **Sending.** Same email-provider dependency as #27 (Resend) and the AI
    scribe item. Also needs SPF/DKIM on the business's domain, or replies
    come from an Avansa address. That affects deliverability and trust.
  - **Approval mode** (PRD §11). Email isn't real-time, so it's a natural
    fit for "AI drafts, owner approves" during the first weeks of a pilot,
    before replies go out on their own.
  - **Filtering.** Newsletters, receipts, spam and vendor mail mustn't get AI
    replies. Decide what gets answered at all.
  - **Threading and attachments.** Map an email thread to a conversation, and
    decide what to do with photos (e.g. a picture of the broken unit).
  - **Prompt injection.** Email bodies are untrusted input that can carry
    instructions. Tools that act (booking, sending) need the same guardrails
    as chat, and maybe tighter ones.
  - **Model.** Add `email` to the conversation `channel` values. Everything
    stays tenant-scoped.

- **Customer campaigns: reminders and reactivation ("database
  reactivation" / win-back)** (requested 2026-10-01; prospects keep asking).
  The owner picks customers from the customer list and sends them a
  reminder or campaign by SMS and/or email. When a customer replies, the
  AI receptionist answers and can book them. That's the part generic
  marketing tools don't do, and why this fits Avansa. Expands #29 and builds
  on #28 (reminders), #30 (customer list) and #27 (email sending).
  **Scope flag:** PRD §18 says "not a marketing automation platform."
  Position this narrowly as *bringing past customers back to book*, not
  general marketing (no drag-and-drop journeys, no newsletters, no lead
  scoring).
  **Planned 2026-11-16 in `docs/plans/contacts-and-campaigns.md`; that plan supersedes this entry: email-only, one send at a time, and its "Consent rules" replace the design below where they differ.**
  David chose to skip a legal review (2026-11-16); the plan's consent rules are deliberately conservative instead.

  *Industry terms:* "database reactivation" (DBR, standard in GoHighLevel
  and agency tooling), "win-back campaign" (lapsed customers), "service
  reminders" (HVAC tune-ups, filter changes), "recall" (dental cleanings).

  **Message types, which decide the consent needed:**
  | Type | Example | Consent bar (SMS) |
  |---|---|---|
  | Transactional | Appointment reminder, booking confirmation (#28) | Comes from the customer's own request; existing 10DLC campaign |
  | Service reminder | "Your annual furnace tune-up is due" | Gray zone. **Treat as marketing** to be safe |
  | Marketing / reactivation | "It's been a year, 15% off a tune-up" | **Prior express written consent** (TCPA), separate 10DLC marketing campaign |
  Email marketing needs no prior consent in the US (CAN-SPAM), but every
  email must have a working unsubscribe link and the business's physical
  address, and opt-outs must be honored promptly. That makes email the
  lower-risk channel to start with, especially for imported lists.

  **Opt-in, from the customer's point of view:**
  - Ask where they already talk to us, with clear wording that names the
    business: a separate, unchecked box in chat or booking ("Send me
    reminders and offers from Mike's HVAC by text. Msg & data rates may
    apply. Reply STOP to opt out."). Agreeing must never be a condition of
    booking.
  - On phone calls, a spoken "yes" isn't *written* consent. Follow up with
    a double opt-in text ("Reply YES to get reminders and offers from Mike's
    HVAC") and count only the YES.
  - Record each consent: customer, business, channel, timestamp, the exact
    wording shown, and where it came from (chat, booking, SMS reply,
    import). Without that record, consent can't be proven if challenged.
  - **Imported lists** (the owner's old spreadsheet): require the owner to
    attest how consent was obtained. With no recorded SMS consent, those
    contacts are email-only. Don't text them marketing just because the
    owner uploaded them.
  - Consent is per business, never shared across Avansa businesses.

  **Opt-out, from the customer's point of view:**
  - Every SMS names the business and says "Reply STOP to opt out." Every
    email has a one-click unsubscribe link.
  - Honor STOP and its variants (UNSUBSCRIBE, CANCEL, END, QUIT) **plus any
    reasonable way of saying no**. Since April 2025 the TCPA counts "please
    stop texting me", an email or a voicemail as a revocation, honored within
    10 business days (aim for immediately). The AI already reads every reply,
    so it can detect these and record the opt-out. That's a real advantage
    over keyword-only tools.
  - Keep marketing and transactional preferences separate where possible:
    opting out of offers shouldn't stop appointment reminders. But a carrier
    STOP blocks *everything* from that number, so on the shared number
    (`SmsOptOut`) one STOP blocks all messages. That's another reason
    marketing likely needs per-business numbers.
  - Send a single confirmation ("You're unsubscribed from Mike's HVAC
    offers"), then nothing more.

  **How the owner selects recipients:**
  - Start from built-in segments derived from data (see the lifecycle status
    on the customer-list item): Prospects, Customers, Lapsed (no booking in
    N months), plus filters for service type, last service date, provider,
    and consent per channel.
  - **Select all** within a filtered segment, or **pick individually** with
    checkboxes. Before sending, show "120 selected: 95 will receive it, 25
    excluded (18 no SMS consent, 4 opted out, 3 no phone)". Ineligible
    contacts are always excluded, and the owner can't override that.
  - Preview the message, send a test to their own phone or email, then send
    now or schedule. **Owner approval required** for every campaign
    (PRD §11). The AI can draft the text, but a person sends it.

  **Sending practices (industry norms):**
  - Quiet hours in the *recipient's* time zone. Federal is 8am–9pm; some
    states are stricter (e.g. FL, OK, MD). Default to 9am–8pm to be safe.
  - Frequency cap per customer (e.g. at most 2–4 marketing messages a
    month). Win-back sequences are short, 2–3 touches.
  - **Exit on reply or booking:** anyone who books or replies leaves the
    sequence right away. Texting "we miss you" to someone who booked
    yesterday destroys trust.
  - Personalize with first name, last service and season. Templates come
    from each business's config, not per-vertical code.
  - Throttle large sends, watch opt-out and complaint rates, and pause a
    campaign automatically if they spike, before carriers flag the
    number.
  - Report sent, delivered, replied, booked, opted out, and revenue from
    bookings that came from the campaign.

  **Dependencies, in order:** customer list with lifecycle status (#30 /
  above) → consent ledger and opt-out detection → email sending (#27) →
  scheduler (#28) → registered 10DLC marketing campaign, likely
  per-business numbers → campaign UI.

- **Missed-call text-back, including calls dropped mid-conversation**
  (requested 2026-10-01). After a call that didn't finish, automatically
  text the caller so the job isn't lost. The classic flow (owner misses the
  call, Avansa texts) is designed in PRD §8.2. A first implementation was
  built and **parked** on 2026-06-21 (`docs/PARKED_SMS_FOLLOWUPS.md`) because
  its SMS code conflicted with the SMS layer shipped later. Start from that
  doc's "How to resurrect" steps rather than from scratch.
  Now that the AI answers forwarded calls, "missed" mostly means a call that
  reached the AI but **ended before the customer got what they needed**. The
  Vapi end-of-call report already has `endedReason` and the transcript, which
  is enough to tell these cases apart.

  **When to text back:**
  | Situation | Text? | Why |
  |---|---|---|
  | Call dropped mid-intake (customer spoke, no lead/booking finished, ended by hang-up, silence, or error) | **Yes**, with context | Highest value: they were already interested. "Looks like we got cut off. You were asking about AC repair…" |
  | Caller hung up early, before saying anything | **Yes**, generic | Often people who hang up when they hear an AI. Many of them prefer texting anyway. The 7 hang-up calls found in prod on 2026-10-01 are this case |
  | System failure (Vapi pipeline error, failed transfer) | **Yes**, and alert the owner | Our fault, not theirs |
  | Owner's own line missed the call, no AI involved (forwarding not set up, line busy) | **Yes** | The original PRD §8.2 case. Needs a Twilio missed-call webhook on the business's number |
  | Call finished normally (lead/booking created, caller said goodbye) | No | They already have a confirmation; a text would be noise |
  | Escalated to a human (callback promised) | No | The team is calling them; a text would duplicate it |
  | Opted out, landline, blocked/unknown caller ID, international, the business's own or staff numbers | No | Can't receive it, or shouldn't get it. `send_sms` already enforces opt-outs |
  | Same number already texted in the last 24h, or they called back and completed | No | One text-back per number per day |
  | Likely spam/robocall (carrier spam flag, repeated sub-2-second calls) | No | Texting robocallers wastes money and hurts the number's reputation |

  **Timing:** send within 1–2 minutes (the industry norm is "within 60
  seconds"), but wait about 60–90 seconds first and cancel if the same number
  calls back in that window. Many dropped callers simply redial. Since they
  just called, texting right away is fine even after hours; it's a reply to
  their call, not a cold message.

  **What the text says** (short, one SMS segment where possible, names the
  business, includes "Reply STOP to opt out"). The rest depends on
  `booking_mode`:
  - `booking_link`: **include the owner's booking link.** "Hi, it's Mike's
    HVAC. Looks like our call got cut off. Book anytime here: <link>, or
    reply to this text."
  - `calendar` (native or Google): there's no public booking page, so invite
    a reply: "Reply here and we'll get you scheduled." Optionally link the
    business's website chat.
  - `preferred_time` / `none`: "Reply with what you need and the team will
    follow up."
  - Mid-call drops reuse what was said: "You were asking about a furnace
    tune-up."
  Keep it free of offers or discounts. That keeps it a conversational
  message, not marketing (see the campaigns item above), but still confirm
  the wording fits the registered A2P 10DLC campaign's sample messages.

  **When the customer replies:** the reply has to go somewhere useful. Today
  `POST /sms/inbound` only handles STOP/START/HELP. The parked work routes
  replies into a `Conversation` so the AI continues over SMS, with the call
  transcript in context (same customer and lead), and the owner sees it in
  the Inbox. Until that exists, a text-back that says "reply here" is a dead
  end. **First version:** send only in `booking_link` mode (the link alone
  is useful), and add the reply-driven version once inbound SMS conversations
  work.

  **Owner controls:** an on/off toggle per business, an editable message, and
  the waiting delay. Show text-backs in the conversation timeline and the
  Follow-ups page.

  **Measure:** text-backs sent, reply rate, and leads/bookings created after a
  text-back (lead `source="missed_call"`). That feeds the "Revenue Recovered"
  KPI the PRD already defines.

  **Dependencies:** a scheduler for the delayed send (shared with #28; the
  parked patch has a dispatcher loop), reconciling the parked SMS code with
  the shipped `send_sms`, inbound SMS conversations, and confirming the A2P
  campaign covers this message type.

- **Reschedule on a callback: find the caller's booking safely**
  (requested 2026-10-01). *Same goal as the older "Returning-customer
  continuity (V1.5)" item in the original build list; this entry has the
  security design for it.* When a customer calls back to reschedule or
  cancel, look up their upcoming booking by phone number and confirm it
  ("I see an appointment on Tuesday at 2pm, is that the one?"). Today this
  **doesn't work**: `reschedule_booking` / `cancel_booking` only find a
  booking through the lead on the *current* conversation
  (`_active_booking_for_lead`). A callback creates a new conversation and a
  new lead, so the original booking is never found and the tool returns "no
  active booking."

  **Core rule: look up by caller ID, never by a number the caller just
  says.** The caller-ID number comes from the call itself (Vapi webhook
  `message.call.customer.number`), so the server can read it without trusting
  the model. A spoken number can be anyone's. Searching on it would let a
  caller learn whether a stranger has an appointment, when, and where. The
  lookup tool should take **no phone argument** on voice and read caller ID
  server-side, so a prompt-injected or confused model can't search
  someone else's number.

  **Tiers of trust (how much to reveal, and what's allowed):**
  | How the caller is identified | Reveal | Allow |
  |---|---|---|
  | Caller ID matches a customer | Day and time only, after they state their name ("Can I have the name on the appointment?"); no address or service notes | Reschedule / cancel |
  | Claims a different number, verifies with a one-time code | Same as above | Reschedule / cancel |
  | Can't verify (no caller ID, landline, phone not with them, code fails) | **Nothing.** Don't confirm whether a booking exists | Record the request with `update_lead_change_request`; the team calls back **the number on file** |
  The fallback in the last row is what banks do ("we'll call you back at the
  number on file"), and the tool already exists.

  > ⚠️ **DEFERRED, do not build without explicit founder confirmation**
  > (decided 2026-10-01). There are no live customers, so nobody is at risk
  > of being impersonated yet. Meanwhile the founder tests by giving fake
  > numbers and other people's real numbers. A verification feature would
  > text codes to those strangers and break the test flow. If this is
  > requested later, stop and confirm first. Build the SMS test-mode guard
  > (below) before it either way. The caller-ID lookup and the
  > "team calls back the number on file" fallback don't send texts and are
  > fine to build.

  **Verifying a different number: one-time code (industry standard,
  recommended).** The AI texts a code to the number the caller gave, and the
  caller reads it back on the same call. This needs only outbound SMS, which
  already works. The alternative, "text back Y if you're expecting this
  call", needs inbound SMS conversations, which aren't built yet, and is a
  weaker check. Practices:
  - **4–6 digits.** Six is the norm; four is acceptable here with the limits
    below, and is easier to read aloud.
  - **Expires in 5–10 minutes.** At most 3 wrong guesses, then fall back to
    "the team will call the number on file".
  - **Rate-limit sends** per destination number and per caller, e.g. 3 per
    hour. Otherwise the feature can be abused to spam a stranger's phone, or
    for SMS toll fraud ("SMS pumping").
  - The text names the business and contains **only the code**: "Your
    Mike's HVAC verification code is 4829. If you didn't request this,
    ignore this message." No appointment details.
  - **Say the same thing whether or not the number is on file** ("I've sent
    a code to that number"). Otherwise the response itself reveals whether
    that number is a customer.
  - Store only a hash of the code, tied to business + conversation + number,
    with an expiry. The model can't read it. The server checks the code the
    caller reads back, via a `verify_code` tool.
  - Log every send, attempt and result for the audit trail (PRD §11).
  - SMS verification codes are their own A2P 10DLC use case ("2FA").
    Confirm the registered campaign covers it.
  - The same mechanism works in **web chat**, which has no caller ID: text
    a code, and the customer types it in.

  **Other details:**
  - **Spoofed caller ID.** Caller ID can be faked. The risk is acceptable for
    moving an appointment, with minimal disclosure (day/time only). If we
    want more, carriers attach a STIR/SHAKEN attestation level to calls (A =
    the carrier vouches for the number). Requiring "A", or the code
    otherwise, is an optional upgrade.
  - **Shared phones** (household, small office): several customers or
    bookings on one number. Ask for the name first and list day and time
    only.
  - **Booking modes:** `calendar` actually moves the booking.
    `preferred_time` / `none` record a change request.
  - `booking_link` bookings live in the owner's own tool (e.g. Calendly), so
    we can't look them up. Re-send the link instead.

  **Related leak, partly fixed 2026-10-01:** `_find_or_create_customer` used
  to **overwrite the stored name** when a caller gave an existing customer's
  number under a different name, renaming a stranger's record. It now needs
  a phone *and* a compatible name to match, and never replaces a name, so a
  different name creates a separate customer. Still open: a caller who gives
  a stranger's number *and* the same name is matched to that record. Fine
  for capturing a lead, but it's why booking lookups must use caller ID or a
  verified number (above), not the claimed number.

- **Customers with more than one phone number** (raised 2026-10-01). Today
  a customer has one `phone`, and customers are matched per business by
  exact phone (`_find_or_create_customer`). A second number (work cell,
  spouse's phone, landline) creates a **separate customer record**, so
  history is split and a callback from the other number isn't recognized.
  Prod on 2026-10-01: 47 customers, 6 name groups appearing under more
  than one number (some may be different people with the same first name).
  Options:
  | Option | Pros | Cons |
  |---|---|---|
  | **A. Keep separate records** (today) | Nothing to build | Split history; a callback on the second number isn't recognized |
  | B. `primary_phone` + `secondary_phone` columns | Small migration | Caps at two, every lookup has to check both, and a third number means redoing it. Paints us into a corner |
  | **C. `customer_phones` table** (one row per number: `customer_id`, `phone`, `label`, `is_primary`, `verified_at`; unique per business + phone) | Any number of numbers, every lookup works the same, room for "verified" | A migration, and lookups go through the table |
  **Recommendation: stay on A for now. Build C (not B) when there's a real
  need, together with a "merge customers" action** on the customer list
  (#30). The owner merging two records is the natural moment a second
  number appears, so no new UI is needed until then. B costs almost as
  much as C and has to be redone later.
  **Rules when C is built:**
  - **Adding a number to an existing customer needs proof:** an owner
    action in the dashboard, or a verified one-time code (see the callback
    reschedule item above). Otherwise a caller could attach *their* number
    to someone else's record, then pass the caller-ID lookup and see or move
    that person's appointments. `update_customer_contact` today changes a
    number on the caller's word alone, so it needs the same rule.
  - **Opt-outs stay per number** (`SmsOptOut`), not per customer. STOP on
    one number doesn't silence the others; that's how carriers work too.
  - **Texting:** send to the primary number unless the customer picked
    another one in this conversation.
  - **Caller-ID lookup** matches any of the customer's verified numbers.

- ~~**Test-mode guard for texts to customers**~~ — **BUILT, THEN REMOVED
  2026-11-18.** Shipped in PR #123 (on by default), made opt-in in PR #124,
  then removed: the founder judged that an owner switching it on by accident,
  so customers silently miss booking links and booking-moved texts, was a
  bigger risk than its value. Test with your own phone number instead. Don't
  re-add without the founder's sign-off. Record:
  [features/customer-texts.md](features/customer-texts.md) "History".

- **Phone numbers outside the US/Canada** (raised 2026-10-01). Phone
  validation (`app/agents/tools/phone.py`) treats a number without a leading
  "+" as US/Canada. A UK caller saying "07700 900123" (UK national format) is
  rejected and asked again. A "+44…" number, and any caller ID (Vapi sends
  E.164), work fine. That's consistent with today's footprint: US Twilio
  number, US-only A2P 10DLC registration, US Vapi numbers. When a non-US
  business signs up, add a per-business default country (e.g.
  `settings_json.phone_country`, derived from the business address) and parse
  with Google's `phonenumbers` library, which knows every country's national
  format. That's a new dependency, so it needs sign-off. Texting non-US numbers
  also needs that country's sender registration.

- **Landing-page voice demos are role-play, not the product** (found
  2026-10-01). The three "Talk to Avansa" buttons on business.avansa.ai
  (`web/app/public/landing.html`, `VAPI_ASSISTANTS`; moved from `index.html`
  2026-10-20, then from `web/landing/business.html` 2026-10-27) start browser calls to Vapi
  assistants created by `scripts/create_demo_assistants.py` from static
  `vapi/{hvac-mikes,medspa-glow,law-smith-partners}.json`, last changed
  2026-06-03. Compared with the real business assistants:
  | | Landing demo assistants | Real assistants (e.g. Mike's HVAC) |
  |---|---|---|
  | Prompt | Hand-written, about 4–5.5k chars, frozen since June | Rendered from `concierge.j2`, current with every fix |
  | Tools | **None, no server URL** | 9 tools via our webhook |
  | Availability / booking | Talks about booking, then reveals at the end "this was a live demo… in production I'd be booking this into Mike's calendar" | Real slots, real booking, lead saved |
  | Shows up in dashboard | No | Yes |
  | Max call length | 3 min | 10 min |
  | Covered by `make deploy-vapi` / drift check | **No** (only businesses with `settings_json.vapi_assistant_id`) | Yes |
  | Model | gpt-4o-mini (OpenAI) | gpt-4o-mini (OpenAI), same |
  The page copy says the demo "runs through an intake, and offers to book,
  exactly like it would for your customers". It doesn't: no real
  availability, no lead, and none of the fixes since June (name
  confirmation, caller-ID number, provider booking, hours, etc.).

  **Also wrong today, quick fix:** the demo footnote says voice audio is
  processed by "our model provider (Anthropic)". Prod voice runs on OpenAI
  (`LLM_PROVIDER=openai`, Vapi model `gpt-4o-mini`), for both the demos and
  the real assistants. It's a privacy disclosure, so correct it (name the
  provider that's actually configured, or say "our AI model providers").
  `privacy.html` is already accurate ("OpenAI and/or Anthropic, depending on
  configuration").

  **Decided plan (founder, 2026-10-01):**
  - **Keep all three buttons.** Back each with a real business's assistant
    (rendered from `concierge.j2`, real tools) and retire the static JSON.
  - **HVAC:** a *new* business with its **own fictional name** (e.g.
    "Eastside Comfort Heating & Air"), not a second "Mike's HVAC". That
    avoids two same-named businesses in the dashboard, and Mike's HVAC (the
    founder's phone line and pitch dashboard) stays untouched. Update the
    demo card label to match.
  - **Med spa / legal:** Glow Med Spa and Smith & Partners already exist in
    prod, have no phone numbers, and aren't used in pitches. Use them
    directly.
  - **Flag them** with `settings_json.landing_demo = true`. Anything that
    cleans up visitor data must refuse unflagged businesses.
  - **End-of-call pitch** ("this was a live demo of Avansa…") goes in each
    demo business's owner instructions, not code.
  - Then `make deploy-vapi` and the drift check cover the demos
    automatically.

  **Keeping the demo calendar open (deliberately minimal):**
  1. **Generous capacity, no code.** 2–3 providers, open 7 days, 8am–8pm.
     Past bookings never block future slots, so at landing-page traffic the
     calendar effectively never fills.
  2. **Manual cleanup script, only if it ever fills.** For flagged businesses
     only, it cancels (sets status, doesn't delete) visitor bookings created
     more than a day ago. Dry run by default, `--apply` to act.
  3. **Automate only if manual runs get annoying:** a nightly scheduled
     GitHub Action calling a small secured "reset landing demos" endpoint,
     so prod DB credentials never go into GitHub.

  **Also for these demos:**
  - "Try saying…" hint under each button (e.g. "My AC stopped working. Can
    someone come tomorrow?"), so visitors know what to ask.
  - A 30–60s **recorded sample call** ("▶ Listen to a sample call") for
    visitors who won't use their mic. Record a real call with the real
    assistant rather than generating both voices.
  - Mind abuse: anonymous visitors now trigger real tool calls and DB
    writes. Keep the 3-minute cap, and consider a per-IP call limit.
    Browser calls have no caller ID; the prompt's no-caller-ID branch
    handles that.

- **Two separate `NativeCalendarAdapter` implementations** (found
  2026-10-01). `app/agents/adapters/native.py` (336 lines, used by
  `booking_tools.get_availability`) and `app/adapters/booking/native.py`
  (281 lines, used through `adapters/booking/factory.get_booking_adapter` and
  the bookings/availability APIs) each have their own `get_availability` and
  `create_booking`. Two copies of the availability rules can drift: a fix to
  lead-time padding, appointment gaps or provider hours can land in one and
  not the other, and the AI's offered slots then disagree with what the
  booking API accepts. Fold them into one implementation (keep the factory
  path, since it's what Google Calendar wraps) and point the agent tools at
  it. Tests exist for both (`tests/agents/test_native_adapter.py`,
  `tests/test_native_adapter.py`), so run both suites while merging.
- **Save the caller-ID number on phone conversations** (found 2026-10-01).
  The Vapi webhook receives the caller's number on every call
  (`call.customer.number`). Since #28 it's used live (for "this number"),
  but it isn't stored anywhere. So when the prod phone cleanup needed
  callers' numbers, two June calls couldn't be recovered (Vapi no longer had
  them), and the owner can't see "called from" on a conversation. Store it
  on the conversation, e.g. a `caller_number` column (migration). Several
  backlog items need it: missed-call text-back, callback reschedule lookup,
  and a callback to the number they actually called from.
- **Inbox "—" tooltip is wrong for hang-up calls** (found 2026-10-01). A
  phone call where the customer never spoke can't be scored, by design (no
  customer turn). Since the "Processing…" fix, its sentiment cell shows "—"
  with the tooltip "Not scored yet, open the conversation to score it", but
  opening it won't score it. Show "No customer speech" (or similar) when
  the conversation has no customer message.
- **`backfill_sentiment.py --dry-run` undercounts** (found 2026-10-01). The
  dry run counts any conversation with a sentiment blob as "skipped", but
  the real run also rescores blobs from an older `prompt_version`. On
  2026-10-01 it predicted 116 and actually scored 118. Make the dry run use
  the same freshness check as `ensure_conversation_sentiment`.

- **Remove the chat widget iframe → Shadow DOM** (low priority; deferred, revisit when a real customer needs tighter visual integration; moved here from the build list 2026-10-02) — Today the embeddable widget is an iframe: `web/landing/widget.js` injects a fixed 420×620 iframe whose src is the Next.js page `web/app/app/widget/page.tsx` (the chat UI), which calls `api/app/api/v1/chat.py`. Motivation to remove: styling/theming flexibility + sizing/overlay friction (the fixed rectangle clips and is hard to fluidly size/position; click-blocking while closed was fixed 2026-09-15 — the widget reports `open` and widget.js shrinks the iframe to the launcher). Proposed replacement: rewrite widget.js as self-contained vanilla JS mounting into a Shadow DOM root (port the ~400-line inline-styled UI + renderBody/LINK_RE link parsing; same /api/v1/chat/config + /message calls unchanged), then delete the now-dead `web/app/app/widget/page.tsx`. Pros: fluid sizing/positioning, easier theming to host look, lighter (no Next.js page boot). Cons: real UI rewrite; weaker isolation than an iframe (Shadow DOM still lets inherited props — font/color/line-height — and aggressive host !important/JS leak in, vs the iframe's hard wall); maintenance surface. **Key gotcha — CORS:** with the iframe every embed's API fetches share one origin (app.avansa.ai) so the fixed allowlist works; remove it and fetches come from arbitrary customer origins, and the global middleware's `allow_credentials=True` (api/app/main.py:117-126, settings.cors_origins) can't be combined with `*`. The public chat endpoints use no cookies, so give them an open CORS policy (any origin, allow_credentials=False) and verify the dashboard's authed calls still work. Decision (2026-06-20, zero customers): KEEP the iframe — the friction is real but unobserved with no live embeds, and most styling/sizing wins are achievable inside the iframe (responsive/collapsing iframe, vh/vw caps for mobile, free restyle of the inner component) without the rewrite or CORS risk. Flip the tradeoff when a customer's site demands integration an iframe can't give. Optional staging when we do it: `data-mode="inline"` flag keeping the iframe path as fallback.

## Original build list (mostly done)

Chat Widget (DONE)
Agent Runtime (DONE)
Lead Page (DONE)
RAG ingestion + retrieval — needed for agent quality; without it the chat widget gives generic answers
Vapi phone webhook → lead creation — proves voice-to-booking end-to-end
Owner SMS notification on auto-book — delivers the new auto-book promise
Missed-call SMS recovery (Twilio) — the headline feature for the landing page
Weekly recovered-revenue email — the value-prove for retention
Google Calendar adapter — for pilots that have it
Dashboard polish — Inbox detail, lead drawer, booking edit forms


Returning-customer continuity (V1.5) — phone number as the durable identity key for BOTH webchat and phone. When the agent has the caller's phone (caller ID on phone; asked in-chat on webchat), look up the business-scoped Customer's open lead + active booking and link them onto the current conversation (conversation.customer_id / lead_id) so reschedule/cancel work across sessions. Yields many-conversations → one lead/booking. Hybrid memory: full replay within a live session, summary + lead/booking state for a phone-identified return (no verbatim transcript replay). Gate booking access behind a lightweight verification (name-on-file match) — phone-only lookup is weak auth (CLAUDE.md §3). Browser localStorage conversation-resume is optional/deferred, keyed per businessId, 7-day window — not the backbone. Touch points: lead_tools.py:80 (extend match or add identify_customer tool), graph.py:89/273, vapi.py:163/235, concierge.j2, web/app/app/widget/page.tsx:49. Tests: extend tests/agents/test_booking_tools.py + a lookup/identify test. See deep-dive: docs/ARCHITECTURE_DETAILS.md §2 (Conversation State & Agent Memory).