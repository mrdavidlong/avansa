# Enable LangSmith tracing for the chat agent

> **Status: PLANNED — not started.** Approach approved; implementation paused so
> we can come back to it. Full plan (context, code snippets, rationale) lives at
> `~/.claude/plans/let-s-enable-langsmith-peaceful-eich.md`. This file is the
> resumable checklist.

**Goal:** every concierge web-chat turn and lead-summary LLM call shows up in
LangSmith as a named, tenant-filterable trace, in dev and prod. Off by default
(no key = zero behavior change). Voice stays out of scope (Vapi runs the model in
its own process). No new dependencies — `langsmith` is already resolved via
`langchain-core`.

**Key gotcha driving the design:** pydantic-settings reads `.env` into the
`Settings` object only; the LangSmith SDK reads `os.environ` directly. So the
`LANGCHAIN_*` vars in `.env` do nothing in dev unless something exports them into
the process env. Milestone 1 closes that gap explicitly.

---

## Milestone 1 — Code + tests (pause here for review)

- [ ] **`api/app/core/config.py`** — declare 3 fields on `Settings`:
      `langchain_tracing_v2: bool = False`, `langchain_api_key: str | None = None`,
      `langchain_project: str = "avansa-dev"`. (Currently undeclared; `extra="ignore"`
      swallows them.)
- [ ] **`api/app/main.py`** — add `configure_langsmith()` helper that, when tracing
      is enabled AND a key is present, exports the 3 vars into `os.environ` via
      `os.environ.setdefault(...)` (setdefault so real shell/prod env wins). Call it
      at module load; add `tracing_active=<bool>` to the existing
      `log.info("avansa.startup", …)` event (mirrors the `sms_creds_loaded` pattern).
- [ ] **`api/app/agents/graph.py:442`** — add `config={run_name, metadata, tags}` to
      the concierge `agent.ainvoke`. `run_name="concierge_chat_turn"`;
      `metadata={business_id, conversation_id, booking_mode: mode,
      llm_provider: settings.llm_provider}`; `tags=["concierge","web_chat"]`.
      (`settings`, `business_id`, `conversation_id`, `mode` all already in scope;
      `settings` imported at graph.py:28.)
- [ ] **`api/app/agents/summarize.py:93`** — add `config={run_name:"lead_summary",
      metadata:{business_id: conv.business_id, conversation_id: conv.id, lead_id},
      tags:["summarize","lead"]}` to the `llm.ainvoke`. (`conv` loaded at
      summarize.py:61; `lead_id` is a param.)
- [ ] **`.env.example`** — the 3 keys already exist (lines 70-73); add a one-line
      note that they're exported to `os.environ` at startup and that
      `LANGCHAIN_TRACING_V2=true` alone is inert without a key.
- [ ] **Tests** — assert `configure_langsmith()` returns False (and doesn't touch
      `os.environ`) with no key; returns True and sets the 3 vars when enabled+keyed;
      `setdefault` doesn't clobber a pre-set env var. Metadata-passthrough can reuse
      the `FakeAgent` pattern in `api/tests/agents/test_graph_availability_refinement.py`.
- [ ] **Verify:** (a) `make dev` with no key → startup log `tracing_active=false`,
      `/healthz` ok; (b) key set in `api/.env` → `tracing_active=true`,
      `os.environ["LANGCHAIN_API_KEY"]` populated; (c) with a real key, drive one
      chat turn + one lead summary → `avansa-dev` project shows a
      `concierge_chat_turn` run and filtering by `business_id` returns it.
      ⚠ The live-trace check (c) needs a real LangSmith key in `api/.env` first.
- [ ] `ruff check` + `ruff format --check` + `make test` (CI has no key →
      `tracing_active=false`, config kwargs inert, existing 328 tests unaffected).

## Milestone 2 — Docs

- [ ] **NEW `docs/LANGSMITH_SETUP.md`** — per-integration setup doc (sibling of
      `LLM_KEYS_SETUP.md`). One-time steps ONLY live here: create API key, pick
      `avansa-dev`/`avansa-prod` projects, dev `.env` block + `tracing_active` check,
      Railway vars, the prod-privacy caveat (transcripts → third party), verify step.
- [ ] **`docs/ARCHITECTURE_DETAILS.md`** — new self-contained section
      **"LangSmith Tracing — how it works"** (add to TOC, lines 10-24). The mechanics
      narrative: auto-instrumentation (global tracer captures every LangChain run, no
      per-call wiring); the env→`os.environ` plumbing detail; trace anatomy
      (reason → tool → result span tree with latency/tokens); tenant tagging via
      `config={metadata}`; the Vapi boundary (voice model runs in Vapi, untraceable);
      relationship to `tool_logs` (durable audit vs. rich visual trace).
- [ ] **`docs/ARCHITECTURE.md`** — §11 "Tracing" (lines 576-591): flip future→present
      ("enabled"), short summary + links to `LANGSMITH_SETUP.md` (setup) and the new
      DETAILS section (how it works). Version table row (line 58): ⏳ V1.5 → ✅.
- [ ] **`docs/OPERATIONS.md`** — §4 (lines 116-132): trim to "how to turn it on" +
      what's wired, link to `LANGSMITH_SETUP.md` instead of re-listing steps. Add new
      subsection **"Using the LangSmith UI"** (daily-use how-tos: read a run, filter
      by `business_id`/`conversation_id`, latency/token/cost, error triage,
      run_name/tag filtering). §7 gaps (lines 217-218): update the "not wired in code"
      bullet to "wired, opt-in via key".

---

## Open decision when resuming

- **Commits:** not yet decided — default is no commit until asked. Confirm whether
  to commit per-milestone or leave the working tree for review.
- **Prod tracing on now vs. deferred:** privacy tradeoff (transcripts to a third
  party) — user's call before enabling in prod.

---

## Conversation sentiment scoring — DONE (2026-07-28)

Built for the interface.ai interview (2026-07-29). Deliberately minimal and
purely additive; full deferred list in `docs/BACKLOG.md` → Group A →
"Conversation sentiment — follow-ups".

- [x] `api/app/agents/sentiment.py` — `score_conversation_sentiment` (one-shot
      structured LLM call) + `ensure_conversation_sentiment` (freshness gate).
      Mirrors `summarize.py`; kept separate so it stays off the booking and
      end-of-call write paths.
- [x] Cached in `conversations.state_json["sentiment"]` — **no migration**.
      Display-only by design; promoting to real columns is the first backlog item.
- [x] Lazy scoring on `GET /conversations/{id}`, wrapped so a failure can't
      break the inbox. Web chat has no terminal event, so opening the thread is
      the reliable trigger.
- [x] Badge + score + one-line reason on the conversation detail page.
- [x] `settings.background_model` as a third model surface (chat / voice /
      background), so retuning voice can't drag scoring cost with it — per L3.
      Documented in `.env.example` and `docs/PRODUCTION_SETUP.md`.
- [x] `build_transcript` extracted from `summarize.py` and shared.
- [x] 15 new tests + suite-wide autouse guard in `conftest.py` so no test can
      make a live sentiment call. Full suite 378 passed.
- [x] Verified end-to-end against real Postgres + real LLM: correct labels,
      1.4s first load / 13ms cached, rescore-on-new-message, and booking keys
      in `state_json` preserved.
- [x] Lesson L19 recorded (flush inside a GET expires `updated_at` → MissingGreenlet).

Added after the initial pass (same session):

- [x] Inbox list column + legend explaining the four labels and the
      negative/frustrated split. Label meanings live in `web/app/lib/sentiment.ts`
      so list and detail can't drift.
- [x] `scripts/backfill_sentiment.py` — scoring is lazy, so conversations nobody
      opened had no badge. Reuses the freshness gate; `--dry-run`/`--limit`.
- [x] Guard: skip conversations where the customer never spoke. Every thread
      opens with the AI greeting, so these were all scoring a meaningless
      "neutral 50" and burying the real signals.
- [x] `updated_at` is pinned across the sentiment write. Sentiment is a derived
      read, and the inbox sorts by `updated_at` — without this, *opening* a
      conversation jumped it to the top of the list.
- [x] Prompt rewrite: `negative` is now the default for an unhappy customer and
      `frustrated` must be earned by evidence the agent mishandled them. On the
      existing corpus this took `frustrated` from ~80 of 90 down to 8.

**Known limitation (accepted):** the Inbox list shows a badge only for
conversations that have been scored — run the backfill after seeding, or open
them. Live-on-every-turn scoring is backlogged.

---

# SMS opt-outs moved to their own ledger — DONE (2026-08-31)

**Problem.** `sms_opt_out` was a flag on `customers.preferences_json`, but
customer dedupe matches phone strings exactly (`lead_tools.py:167`, `:444`), so
the same person reaching us with a differently formatted number got a fresh
`Customer` row with no flag — and `send_booking_link` would try to text someone
who had said STOP. Twilio rejects it (21610), `send_sms` returns an error, and
the agent tells the caller mid-call that the text failed.

Root cause: opt-out was attached to a business-scoped customer record, when US
carriers enforce it on the (sending number, recipient number) pair.

**Shipped.**

- [x] `SmsOptOut` model — `(phone, from_number)` unique, not business-scoped.
      `from_number` is never null; `ALL_SENDING_NUMBERS` (`"*"`) is the sentinel
      for "we don't know which number they texted", which matches every sender.
      A nullable column would have defeated the unique constraint (Postgres
      treats NULLs as distinct) and let repeated STOPs pile up rows.
- [x] Migration `fef869ed3c0f` — creates the table, backfills from the old JSON
      flag (deduping numbers that normalize together), drops the stale key.
      `downgrade()` restores the flag, so the round-trip is lossless. Verified
      upgrade → downgrade → upgrade against the dev DB.
- [x] Opt-out check moved into `send_sms`, ahead of the credential check — an
      opt-out is a policy decision, so it must behave the same in dev without
      Twilio as in prod. New `SmsResult.status = "opted_out"`.
- [x] `send_booking_link` dropped its local check and branches on the new status
      with its own message (a standing decision, not a retryable failure).
- [x] Webhook now reads Twilio's `To` — previously discarded — so opt-outs
      record which Avansa number was texted.
- [x] Tests: `tests/test_sms_opt_out.py` (ledger scoping + send enforcement),
      rewritten `tests/test_api_sms.py`, duplicate-customer-row regression in
      `tests/agents/test_send_booking_link.py`. Regression confirmed failing
      against the old logic before the fix.
- [x] Docs: CLAUDE.md, SMS_AND_FOLLOWUPS_SETUP.md, ARCHITECTURE_DETAILS.md,
      PARKED_SMS_FOLLOWUPS.md, .env.example.

**Deliberately not done — follow-ups.**

- [ ] **Normalize phone on customer dedupe** (`lead_tools.py:167`, `:444`). The
      duplicate rows this fix routes around still corrupt customer history and
      lead attribution. Needs its own data migration over existing rows.
- [ ] **Per-business sending numbers.** `.env.example` used to claim
      `business.settings_json.twilio_from_number` overrides existed; nothing read
      it, and the line has been corrected. Real per-tenant numbers mean buying in
      Twilio and importing into Vapi (Vapi's own numbers can't do SMS), plus A2P
      10DLC brand + campaign per business. The ledger is already keyed for it.
- [ ] **The test suite can make live Twilio calls.** With creds in `.env`, any
      un-stubbed `send_sms` path hits the real API — observed a live 21608 while
      verifying this work. Worth an autouse fixture that clears the creds.
