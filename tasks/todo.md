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
