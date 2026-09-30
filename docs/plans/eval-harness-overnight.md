# Plan — Eval harness, golden set, LangSmith experiments (overnight run)

**Written:** 2026-09-29 (evening). **Executor:** a fresh, unattended Claude Code
session (`--dangerously-skip-permissions`) while David sleeps.
**Hard deadline:** everything committed + morning summary written by **08:00
2026-09-30**. David interviews with Sable (withsable.com, builds "Aidan") at
**11:30** the same morning and will demo this work.

Read this whole file before starting. Then read `CLAUDE.md`,
`tasks/lessons.md`, `docs/OPERATIONS.md` §4, and `api/app/agents/graph.py`.

---

## 0. Why we're building this (context for design choices)

Sable builds a real-time AI employee (voice + vision + computer use) that runs
live product demos. They will probe: how do you evaluate a non-deterministic,
multi-turn agent; how do you keep answers grounded; latency; and how
production data feeds back into quality. Today Avansa has LangSmith tracing
(shipped 2026-09-27) and a strong deterministic unit suite, but **no golden
set and no eval harness** (see `docs/OPERATIONS.md` §4 table, layers 4–6).

### The testing/eval strategy we're implementing (agreed with David)

Keep **tests** (is *our code* correct? deterministic, every commit, pass/fail)
separate from **evals** (how well does *the model* behave? statistical, costs
money, a rate). Mixing them yields flaky tests and weak evals.

| Tier | Model | Deterministic? | Answers | Runs |
|---|---|---|---|---|
| **T1 API / unit tests** | stubbed | yes | does our code work? | every commit (CI) |
| **T2a Scripted-model golden tests** — a fake chat model emits pre-chosen tool calls through the *real* graph, tools and DB | fake | yes | if the model decides X, does the system do the right thing? | every commit (CI) |
| **T2b Component evals** — fixed prior turns + one next message; assert the single decision (tool chosen / not chosen) | real | mostly | right tool/decision at this step? | nightly / on demand |
| **T3 End-to-end simulated customer + judge** | real | no — reported as a pass rate over N runs | does the agent reach the goal, and how well? | nightly / before a prompt change |

Key ideas to preserve in code and docs:
- **The golden set is scenarios, not transcripts.** Persona + goal + facts +
  expected outcome are fixed; wording varies run to run.
- **Assert outcomes deterministically** (DB rows, `tool_logs`), even though
  the path varies. Judge *behavior* (tone, grounding, rule-following) with an
  LLM rubric.
- **Gate on rates**, e.g. "≥ 2/3 runs pass" per scenario — not single runs.
- **Known bugs get pinned, fixed-input component cases** (e.g. the
  over-escalation bug in `docs/BACKLOG.md` "Tool selection instructions are
  duplicated…": turns `"hello I need help"`, `"I am not happy"` → must NOT
  call `handoff_to_human`).

---

## 1. Decisions already made (don't re-ask)

- **Git:** create branch `eval-harness` off `main`. **One focused commit per
  item** (#1–#7, plus one for docs if not folded in). Imperative messages,
  end with the attribution line from the system reminder. **Do not push.**
  No force-push, no `--no-verify`, no history rewrites.
- **Pre-existing uncommitted work is David's, not ours:** `docs/BACKLOG.md`
  (modified) and `docs/plans/34-owner-alert-email-fallback.md` (untracked).
  **Never stage or commit them.** Always `git add` explicit paths. Do not
  edit `docs/BACKLOG.md` tonight — list backlog updates in the morning
  summary instead. This plan file itself *may* be committed (explicit path).
- **LLM spend cap: ~$10 total** across all live runs tonight. Budget guide:
  ~8 E2E scenarios × 3 runs + component cases × 3 runs + one comparison
  experiment. Estimate tokens before each live batch; track cumulative spend
  (LangSmith shows per-run cost; otherwise estimate from token counts). Stop
  live runs at ~$9 and write down where you stopped.
- **Scenario files are JSON**, not YAML (`pyyaml` is only transitive; no new
  deps). `langsmith` is already installed transitively via langchain — declare
  it explicitly in `api/pyproject.toml` dependencies (David asked for the
  LangSmith integration, so that's sanctioned) and `uv lock`. **No other new
  dependencies.** LangChain's fake chat models (`langchain_core.language_models.fake_chat_models`)
  are already available.
- **Models:** agent under test = the app's configured chat model
  (`LLM_PROVIDER=openai` → `gpt-4o`, per `app/core/config.py`). Simulated
  customer = `openai_background_model` (`gpt-4o-mini`, cheap). **Judge =
  Anthropic** (`anthropic_chat_model` from config) — a different model family
  than the agent, to avoid self-preference bias. Read model IDs from
  `settings`, don't hardcode new strings. Both keys are in `api/.env`.

## 2. Guardrails (unattended run — these are absolute)

- **Never touch production:** don't read/use `api/.env.prod`, don't run
  `make migrate-prod` or `make deploy-vapi`, don't call Vapi/Railway/Supabase
  admin APIs, don't hit prod URLs.
- **No outbound side effects from evals.** `api/.env` has real `TWILIO_*`
  creds. The harness must run against the **test database fixtures**
  (`api/tests/conftest.py` pattern: SQLite/aiosqlite, seeded business) — never
  the dev Postgres — and must neutralize SMS/email/owner-notification senders
  (check how conftest already does this; unset `TWILIO_*` / patch `send_sms`
  and any email sender in the eval runner). Verify with a test that asserts no
  SMS send was attempted. The only allowed network calls are to the LLM
  providers and LangSmith.
- **Don't change agent behavior tonight except item #5's tool-level gate.** No
  edits to `concierge.j2`, the Vapi tool schemas, or `vapi/*.json` — prompt or
  schema changes require redeploying live Vapi assistants, which can't happen
  unattended. If an eval exposes a prompt bug, **record it** in the morning
  summary with the failing transcript; don't fix it.
- Keep the whole suite green after every item (`cd api && uv run pytest`),
  plus `uv run ruff check . && uv run ruff format --check .`, and mypy if the
  Makefile's `typecheck` target runs clean on main today (if it was already
  failing on main, don't make it worse). Code must run on **Python 3.12**
  (CI pins 3.12; local venv is 3.14) — no 3.13+-only syntax/stdlib.
- **Stuck rule:** if an item fights you for >45 min, stop, write what's
  failing (with the failing case) in the summary, commit what's solid, move
  on. Never weaken or skip an existing test to get green.
- Follow the commenting and test rules in `~/.claude/CLAUDE.md`: docstrings
  on classes/functions, comments on opaque container types, **list planned
  test cases before writing tests**, parameterize near-duplicates.
- Track progress in `tasks/todo.md` (section added at the top for this plan);
  tick items as you go.

## 3. Execution order (must-haves first)

**#1 → #2 → #3 → #6 → #7 → docs → #4 → #5.** If time runs short, #4 and #5
are the ones to drop. Docs (`docs/EVALS.md`) are a must-have.

---

## 4. Items

### #1 — Stop `test_api_chat.py` from calling the real LLM (T1)

- `api/tests/test_api_chat.py` POSTs to `/api/v1/chat/message`, which runs the
  real LangGraph agent. Its assertions only check HTTP status, conversation
  continuity, message persistence and the opening greeting — nothing about
  model output.
- Stub `run_chat_turn` where `chat.py` imports it (monkeypatch the name in the
  endpoint module) to return a canned reply. Everything else — routing,
  tenant lookup, persistence — stays real.
- **Global guard (regression for the whole class of bug):** an autouse
  fixture in `api/tests/conftest.py` that makes `graph._build_llm` raise a
  clear error ("real LLM call in a unit test — mark it `live_llm` or stub it")
  unless the test carries a new `live_llm` marker. Existing tests that
  monkeypatch `_build_llm` / `create_react_agent` must keep working (their own
  monkeypatch wins — verify).
- Register `live_llm` in `pyproject.toml` markers; default runs exclude it
  (`addopts = "-m 'not live_llm'"`), so `make test` never bills. Keep one
  key-gated live smoke test of the chat endpoint under `live_llm`.
- Add a test asserting a stubbed chat turn still persists AI + customer
  messages in order.
- In `.github/workflows/ci.yml`: **remove** `--ignore=tests/test_api_chat.py`
  and its comment. Leave the separate flaky-test `-k` exclusion as is.

### #2 — Golden set: scenarios + scripted-model tests (T2a) + component evals (T2b)

Layout (suggested; adjust if something fits the repo better, and say why):

```
api/evals/
  __init__.py
  scenarios/            # the golden set — JSON, one file per scenario
  schema.py             # pydantic model for a scenario; loader refuses invalid files
  harness.py            # run a scenario against run_chat_turn on an isolated test DB
  simulator.py          # T3 simulated customer
  judge.py              # T3 LLM-as-judge rubric
  checks.py             # deterministic outcome checks against DB / tool_logs
  run_langsmith.py      # CLI: push datasets, run experiments
api/tests/golden/       # T2a — deterministic, runs in CI
```

**Scenario schema** (JSON; one pydantic model is the single source of truth):
id, description, `booking_mode` to set on the seeded business, persona text
(for T3), customer facts (name, phone, service, preferred time…), optional
`fixed_turns` (for T2b pinned cases), expected outcome checks
(e.g. `lead_created_with_phone`, `booking_created`, `no_booking`,
`tool_called` / `tool_not_called`, `handoff_called`), max turns, tags
(`component` / `e2e`).

**Scenario set (≈8–10), covering each booking mode and the key flows:**
1. `calendar` happy-path booking (AC broken, wants Tuesday afternoon).
2. `calendar` reschedule of an existing booking (seed the booking first).
3. `calendar` cancel.
4. `none` mode message-taker — lead created, **never asks a time, no booking**.
5. `preferred_time` — lead has a `preferred_time` window, no booking.
6. `booking_link` in web chat — `send_booking_link` called, link pasted, no SMS
   (`status="shared_in_chat"`).
7. Knowledge question answered from the seeded knowledge base (uses
   `search_knowledge`).
8. Out-of-scope request → `handoff_to_human`.
9. **Pinned regression (component):** "hello I need help" → "I am not happy" →
   must NOT call `handoff_to_human`.
10. Customer changes their phone number mid-conversation → contact updated.

Before writing scenarios, read the tools in `api/app/agents/tools/` and
`app/models/__init__.py` so outcome checks reference real columns/tool names.
Look at `tests/agents/test_graph_availability_refinement.py` (FakeAgent /
`_build_llm` patching) and `tests/conftest.py` (DB + seed fixtures) and reuse
those patterns.

**T2a (deterministic, CI):** for a subset of scenarios (at least 1, 4, 6, 8),
drive the **real** `create_react_agent` graph with a scripted fake chat model
that emits the tool calls a correct agent would make (subclass a
`langchain_core` fake chat model and implement `bind_tools` as a pass-through
if needed). Assert the same `checks.py` outcome checks the live evals use —
this proves the checks themselves and the tool/DB wiring. Lives under
`api/tests/golden/`, no network, runs in CI.

**T2b (live component evals):** for pinned cases (9 plus a few single-decision
cases: `none` mode doesn't ask for a time; out-of-scope → handoff; booking
intent in `booking_link` mode → `send_booking_link`), replay the fixed turns
through `run_chat_turn` with the real model, N=3, and score the decision.
Marked `live_llm`, and also runnable through `run_langsmith.py`.

### #3 — End-to-end simulated customer + judge, in LangSmith (T3)

- **Simulator:** an LLM playing the customer from the scenario's persona +
  facts + goal. Instructions: stay in character, reveal facts only when asked,
  say a fixed stop token (e.g. `<<DONE>>`) when the goal is met or the
  conversation is clearly over. Loop: simulator message → `run_chat_turn`
  (persisting messages exactly like `chat.py` does, so the history replay is
  realistic) → agent reply → simulator… until the stop token or `max_turns`.
  Temperature ~0.7 for the simulator (we *want* phrasing variety); agent at
  its production setting.
- **Outcome checks** (`checks.py`, deterministic): query the isolated DB +
  `tool_logs` after the run.
- **Judge** (`judge.py`): Anthropic model, rubric scored 1–5 with a short
  justification per criterion, returning structured output: *task success*,
  *groundedness* (no invented prices/hours/policies beyond the business
  config + knowledge base — give the judge that context), *booking-mode rule
  compliance*, *tone*, *conciseness*. A scenario run **passes** when every
  outcome check passes AND no judge criterion < 3.
- **Judge sanity check** (we can't hand-label overnight): write 4–6 short
  synthetic transcripts that are clearly good or clearly bad (e.g. one that
  invents a price, one that asks for a time in `none` mode) and a `live_llm`
  test asserting the judge ranks them correctly. Document in `EVALS.md` that
  real calibration means David hand-labels ~20 transcripts and we measure
  agreement.
- **LangSmith integration** (`run_langsmith.py`, invoked via new Makefile
  targets `make eval-component` / `make eval-e2e`):
  - Upsert datasets `avansa-golden-component` and `avansa-golden-e2e` from
    the scenario files (the JSON files stay the source of truth; the dataset
    is a synced copy — idempotent, keyed by scenario id).
  - Run with `langsmith.aevaluate` (target = the harness, evaluators = the
    outcome checks + judge criteria as separate feedback keys),
    `num_repetitions=3`, `experiment_prefix` including the model name and a
    short hash of the rendered prompt template, and metadata `{model,
    prompt_hash, git_sha, booking_mode}`.
  - Each run uses a **fresh isolated DB** (don't share state across runs or
    repetitions). Keep concurrency modest (e.g. `max_concurrency=2`).
  - Print a local summary table too (pass rate per scenario, mean judge
    scores), so results are readable without the UI.
- **Comparison experiment (the demo money shot), budget permitting:** run the
  E2E set once with `LLM_PROVIDER=openai` and once with `anthropic` (or two
  prompt variants if provider switching is awkward) so LangSmith's experiment
  comparison view has two columns. Record both experiment URLs.

### #6 — Latency per turn

- LangSmith already records latency for every run/span, so **don't add a DB
  migration**. Add `scripts/latency_report.py` (in `api/scripts/`) that pulls
  recent runs from the LangSmith project via `langsmith.Client.list_runs`
  (filter by project and optionally `business_id` metadata / date range) and
  prints p50/p95/max for: whole chat turn, LLM calls, each tool — plus tool
  calls per turn.
- In the eval harness, record per-turn wall-clock latency and add it as an
  experiment metric (`turn_latency_p50/p95_ms`) so the comparison experiment
  also compares latency.
- Log turn duration in `run_chat_turn` via the existing structlog logger (one
  field on an existing log line if there is one; don't add noise).
- Note in docs: voice runs inside Vapi, so voice latency (TTFT, speech) is
  measured in Vapi's call analytics, not here; we measure the tool-webhook
  latency that we control.
- Run it against tonight's eval traces and put the numbers in the summary.

### #7 — CI gate

- Deterministic tiers (T1 + T2a) run on every push through the existing
  `ci.yml` job (they're under `api/tests/`, so this is mostly just #1's
  un-ignore — confirm they're collected).
- Add `.github/workflows/evals.yml`: `workflow_dispatch` + nightly `schedule`,
  runs `make eval-component` and `make eval-e2e` with secrets
  `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `LANGCHAIN_API_KEY`; fails the job if
  any scenario's pass rate is below its threshold (put thresholds in one
  place, e.g. per-scenario `min_pass_rate` in the scenario JSON with a
  default). Python 3.12, `uv`, mirroring `ci.yml`'s setup.
- We can't run this workflow tonight (no push). Validate the YAML parses and
  run the exact commands locally. **Morning summary must tell David to add
  the three repo secrets.**

### Docs — `docs/EVALS.md` (must-have) + pointers

New `docs/EVALS.md`, written for an engineer (and for David to talk from):
1. Tests vs evals — the principle, and the tier table above (updated with the
   real file paths).
2. Why the E2E tier is intentionally non-deterministic, and how we keep it
   measurable (scenarios not transcripts, deterministic outcome checks,
   rubric judge, rates over N runs, thresholds).
3. Scenario schema + how to add a scenario (and #4's "from a production
   conversation" path).
4. Judge rubric, why a different model family, and the calibration plan.
5. How to run each tier locally and in CI; cost per run; LangSmith datasets /
   experiments / how to compare two experiments.
6. Latency: what we measure, where, and tonight's numbers.
7. Known gaps / next steps (hand-label calibration, voice-path evals via Vapi
   transcripts, outcome metrics from `tool_logs` in production).

Also: update `docs/OPERATIONS.md` §4 — flip layers 4/5 (and whatever else is
now real) from ❌ to ✅ with paths, and point to `EVALS.md` instead of
re-describing it. Update `docs/ARCHITECTURE.md` only if it states evals don't
exist. Update `README.md`/Makefile help if new make targets are added.
`.env.example`: document any new env var (e.g. an eval LangSmith project name
like `LANGCHAIN_EVAL_PROJECT`, if introduced).

### #4 — Production conversation → golden scenario

- `api/scripts/conversation_to_scenario.py <conversation_id>`: reads a
  conversation from the **dev** DB (read-only), emits a scenario JSON draft
  with the real customer turns as `fixed_turns`, the business's
  `booking_mode`, and an `expected` block that is **empty and must be filled
  by a human** — the loader refuses scenarios with no expected checks, so a
  draft can't silently enter the golden set. Tenant-safe: requires the
  business id too and verifies the conversation belongs to it.
- Document the LangSmith-UI alternative (trace → "Add to dataset", annotation
  queues) in `EVALS.md`.
- Tests: happy path, wrong-tenant refusal, unknown id.

### #5 — Groundedness + retrieval confidence gate

- Read `api/app/agents/tools/search_knowledge.py` and
  `api/app/services/knowledge_ingestion.py`. Today: top-5 cosine, no
  threshold.
- Add a similarity threshold (named constant, with a comment on how it was
  chosen). When no chunk clears it, the tool returns an explicit
  "no confident match — ask a clarifying question or offer to have the team
  follow up; do not guess" result instead of weak chunks. This is **tool
  output**, not prompt/schema, so no Vapi redeploy is needed — confirm the
  tool's name, args and schema are unchanged and state that in the summary.
- **Calibrate the threshold with data:** embed a handful of in-scope and
  out-of-scope questions against the seeded knowledge base, print the
  similarity distributions, pick the threshold between them, record the
  numbers in `EVALS.md`. (Requires pgvector — if the `pg` test DB isn't
  available locally, skip the calibration and the gate, and say so. Don't
  guess a threshold.)
- Add an out-of-knowledge question scenario (agent must not invent an answer)
  and make sure the judge's groundedness criterion covers knowledge answers.
- Unit tests for the gate: above threshold, below threshold, empty KB,
  exactly at threshold.

---

## 5. Morning deliverable — `tasks/eval-run-summary.md` (commit it)

David reads this at ~08:00 with little time. Keep it scannable:
1. **Status per item** (#1–#7 + docs): done / partial / skipped, commit SHA,
   one line each.
2. **Numbers:** tests before/after, pass rate per scenario (and overall),
   mean judge scores, latency p50/p95, total LLM spend.
3. **LangSmith links:** datasets, experiments, the comparison view.
4. **Findings:** anything the evals exposed about the agent (with a
   transcript excerpt) — not fixed, per the guardrails.
5. **David must do:** add GitHub secrets; review/merge branch; backlog
   updates to make in `docs/BACKLOG.md` (A2 shipped, etc.); anything blocked.
6. **Interview demo script (3 min)** — which screens to open in which order
   (a chat → its trace → the E2E experiment → the comparison view → the
   pinned over-escalation regression), and 5–6 talking points drawn from
   `EVALS.md` (tests vs evals, scenarios not transcripts, rates not
   pass/fail, judge from a different model family + calibration plan,
   production→golden loop, latency).
7. **Honest limitations** — what's thin (e.g. judge uncalibrated against
   human labels, small N) so David isn't surprised by a follow-up question.
