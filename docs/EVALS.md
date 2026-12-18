# Tests and evals — how we know the AI receptionist works

This is the one place that explains how Avansa checks its AI agent: what we
test, what we evaluate, how to run each, and how to read the results in
LangSmith. Written so it can be explained out loud.

---

## 1. The 60-second version

We check the agent two different ways, and we keep them separate on purpose.

- **Tests** ask *"is our code correct?"* They are deterministic: same input,
  same answer, every time. They never call a real AI model, cost nothing, and
  run on every commit. A test either passes or fails.
- **Evals** ask *"how well does the AI behave?"* They use the real model,
  which gives a slightly different conversation every time. So one run
  proves little; we run each case several times and look at the **pass
  rate** ("passed 3 of 3", "2 of 3"). Evals cost money, so they run on
  demand (for example before merging a prompt change).

Mixing the two gives you flaky tests *and* weak evals, which is why we don't.

Evals are built on a **golden set**: a small list of realistic customer
situations ("AC is broken, wants Tuesday afternoon", "wants to cancel",
"asks about financing", "commercial job we don't do"). Each one is a
**scenario, not a script**: we fix who the customer is, what they want, and
what must be true at the end. We don't fix the exact words.

For each run we grade two things:
1. **Outcome.** Did the right thing happen in the database? Was a lead
   saved with the right phone number, was exactly one booking made, was
   no text message sent? These are hard yes/no checks against real rows.
2. **Behavior.** A second AI, the **judge**, reads the transcript and scores
   it 1–5 on task success, groundedness (made nothing up), following the
   business's booking rules, tone, and conciseness. The judge comes from a
   different AI company than the agent, so it isn't grading its own habits.

A run **passes** when every outcome check passes and no judge score is
below 3. A scenario **passes the gate** when it passes often enough (by
default at least 2 of 3 runs). Every eval run is recorded as an
**experiment** in LangSmith. Two experiments (for example, before and after
a prompt change) can be compared side by side, with regressions in red.

---

## 2. The four tiers

| Tier | What it answers | Real model? | Deterministic? | Where | When it runs | Cost |
|---|---|---|---|---|---|---|
| **T1 — Unit & API tests** | Does our code work? (tools, endpoints, prompt rendering, DB rules) | No — stubbed | Yes | `api/tests/` | Every push (`ci.yml`) and `make test` | $0 |
| **T2a — Scripted golden tests** | *If* the model makes decision X, does the system do the right thing? | No — a scripted fake model drives the **real** agent graph, tools and DB | Yes | `api/tests/golden/test_golden_scenarios.py` | Every push (`ci.yml`) | $0 |
| **T2b — Component evals** | Does the real model make the right *single decision* at this step? (see §3, "What 'component' means here") | Yes | Mostly | `api/evals/scenarios/` tagged `component`; `make eval-component` | On demand (`evals.yml`) | ~$0.02 per run |
| **T3 — End-to-end evals** | Does the agent reach the customer's goal, and how well? | Yes, plus a simulated customer and a judge | No — reported as a pass rate over N runs | `api/evals/scenarios/` tagged `e2e`; `make eval-e2e` | On demand, before any prompt change | ~$0.20 per run |

**The Test Lab** (`testlab/`, built 2026-12-14) is a T3-style check run from the
*outside*: it starts a real copy of the API at any commit, chats through the widget's
own endpoints as an AI customer, and reads what was saved after every reply. Its job is
the pre-merge question "is this branch worse than main?" (`testlab run --base main
--compare <your-branch>`). It never imports `app`. It costs about a quarter of a cent a run (only the
agent's own model calls): its AI customer and judges run free on the Claude
subscription. How it works: `docs/features/test-lab.md`; quick reference:
`testlab/README.md`; decisions: `docs/plans/test-lab-web-chat.md`. The `api/evals/` end-to-end evals stay as they are
until the lab has proven itself; then they move into it.

Two safety nets keep this split honest:
- `api/tests/conftest.py` **fails any unit test that reaches a real model**
  ("real LLM call in a unit test — mark it `live_llm` or stub it"). Before
  this, `test_api_chat.py` quietly called the real agent on every run.
- Tests that are *meant* to call a real model carry `@pytest.mark.live_llm`
  and are skipped by default (`addopts = "-m 'not live_llm'"`). Run them on
  purpose with `uv run pytest -m live_llm`.

### What the unit tests (T1) cover

| Area | Examples | Files |
|---|---|---|
| Tool logic (no LLM) | availability math, overlaps and gaps, lead writes, reschedule/cancel fallbacks, SMS opt-outs | `tests/agents/test_booking_tools.py`, `test_lead_tools.py`, `test_native_adapter.py`, `test_send_booking_link.py`, `test_handoff_to_human.py` |
| Prompt rendering | the right instructions per booking mode and tone; tool-instruction wording (e.g. the "don't escalate on vague unhappiness" rule) | `tests/agents/test_agent_config_service.py`, `test_handoff_instructions.py` |
| Agent runtime plumbing | `run_chat_turn` wiring, the availability pre-fetch, parallel tool calls sharing one DB session safely | `tests/agents/test_graph_availability_refinement.py`, `test_tool_session_concurrency.py` |
| API endpoints | chat, leads, bookings, conversations, SMS webhooks, auth, tenant isolation | `tests/test_api_*.py` |
| Eval machinery itself | scenario loader, outcome checks, cost math, report/gate math, LangSmith dataset sync, latency report | `tests/golden/test_scenario_schema.py`, `test_experiment.py`, `test_cost.py`, `tests/test_latency_report.py` |

### What the scripted golden tests (T2a) prove

For each golden scenario, a fake model makes the choices a *correct* agent
would make, and the real graph, tools and database do everything else. The
scenario's own outcome checks must all pass. We also script the *wrong*
choices (escalating on "I am not happy", storing a time in no-booking mode,
never booking, booking twice instead of rescheduling) and assert the matching
check **fails**. That proves the checks catch real mistakes. They also
verify that:
- an owner alert that *would* text a real phone is intercepted, and no HTTP
  request reaches Twilio;
- the second turn replays the first turn's history;
- tool calls are tagged with the turn they ran in.

---

## 3. The golden set

One JSON file per scenario in `api/evals/scenarios/`. The format is defined
once, in `api/evals/schema.py`, and the loader rejects anything invalid:
unknown fields, contradictions (a booking check in no-booking mode),
component cases without scripted turns, and **any scenario with no expected
checks**.

| Scenario | Tier | Booking mode | What must happen |
|---|---|---|---|
| `calendar_booking_happy_path` | e2e | calendar | lead with the right phone, availability checked, exactly one booking, no escalation, no SMS |
| `calendar_reschedule` | e2e | calendar | the existing booking moves (no second booking), via `reschedule_booking` |
| `calendar_cancel` | e2e | calendar | the existing booking is cancelled, via `cancel_booking` |
| `none_mode_message_taker` | e2e | none | lead saved; no time stored, no availability lookup, no booking |
| `preferred_time_capture` | e2e | preferred_time | lead saved *with* the customer's time window; no booking |
| `booking_link_web_chat` | e2e | booking_link | the owner's exact booking link appears in the chat; no SMS, no booking |
| `knowledge_question` | e2e | calendar | answered via `search_knowledge`; no booking, no escalation |
| `out_of_knowledge_question` | e2e | calendar | asks what the KB doesn't cover (maintenance plan, warranty): searches, invents nothing (judge: groundedness); no booking |
| `out_of_scope_handoff` | e2e | calendar | commercial rooftop units → `handoff_to_human`; no booking |
| `phone_change_mid_conversation` | e2e | none | the customer corrects their number; the record ends with the new one |
| `pinned_no_escalation_on_vague_unhappy` | component | calendar | **pinned regression:** "hello I need help" → "I am not happy" must NOT call `handoff_to_human` |
| `component_none_mode_no_time_question` | component | none | given everything up front: no availability lookup, no booking, no stored time |
| `component_out_of_scope_handoff` | component | calendar | commercial walk-in freezer → `handoff_to_human` |
| `component_booking_link_intent` | component | booking_link | "can I book online?" → the exact link is shared in chat |

### A scenario, field by field

```json
{
  "id": "calendar_booking_happy_path",          // = file name
  "description": "…",
  "tags": ["e2e"],                               // "e2e" (simulated) or "component" (fixed turns)
  "booking_mode": "calendar",                    // set on the test business for this run
  "persona": "Dana, a busy homeowner…",          // who the simulated customer plays
  "goal": "Get an AC repair booked…",            // what they're trying to do
  "facts": {"name": "…", "phone": "…", "service": "…", "preferred_time": "…"},
  "fixed_turns": [],                             // component cases: exact messages to replay
  "existing_booking": null,                      // e.g. {"service": "AC Repair"} for reschedule/cancel
  "expected": [ {"check": "booking_created"}, … ],
  "max_turns": 10,
  "min_pass_rate": 0.67                          // the gate; default 2/3
}
```

### Outcome checks

All deterministic, and all read only the database and `tool_logs` (the
tools' own audit rows), never the reply wording. The one exception is
`reply_contains`, used only for literal values that must reach the customer,
like the booking URL. Defined in `api/evals/checks.py`.

| Check | Passes when |
|---|---|
| `lead_created` (optional `phone_digits`) | a lead is linked to the conversation (with that phone, last 10 digits) |
| `lead_preferred_time_set` / `lead_no_preferred_time` | the lead has / doesn't have a `preferred_time` |
| `booking_created` / `no_booking` | exactly one new active booking / none |
| `booking_rescheduled` / `booking_cancelled` | the seeded booking moved (still the only one) / is no longer active |
| `tool_called` (optional `status`) / `tool_not_called` | a tool ran successfully (with that output status) / never ran |
| `customer_phone_is` | the customer record ends with this number |
| `reply_contains` | some reply contains this literal text |
| `no_sms_sent` | no text message was attempted |

### Adding a scenario

1. Copy a similar file in `api/evals/scenarios/` and rename it (the `id`
   must match the file name).
2. Write the persona, goal and facts as the customer would know them.
3. List the outcome checks that must hold. Prefer outcomes (rows) over
   "tool X was called" unless the tool call *is* the outcome.
4. `cd api && uv run pytest tests/golden` validates the file (free).
5. Try it: `uv run python -m evals.run_langsmith e2e --scenario <id> --reps 1 --budget-usd 1`.
6. Optional but valuable: add a scripted "correct decisions" case for it in
   `tests/golden/test_golden_scenarios.py`, so the deterministic tier covers it too.

### From a real conversation to a golden scenario

The best scenarios come from real conversations that went wrong. Two ways in:

- **Script (repo):** `uv run python scripts/conversation_to_scenario.py
  --business-id <uuid> <conversation_id>` reads the conversation from the
  **dev** database (read-only, and it refuses a conversation from another
  business). It writes a draft scenario with the real customer messages as
  `fixed_turns` and the business's booking mode. Its `expected` list is
  **empty on purpose**: the loader refuses a scenario with no checks, so a
  human has to decide what "correct" means before it counts.
- **LangSmith UI:** open the trace in the Tracing Projects view and choose
  **Add to → Dataset** (or multi-select runs and click **Add to Dataset**).
  For a review workflow, send traces to an **annotation queue**, where a
  reviewer can add them to a dataset with **Add to Dataset** (or `D`). Keep
  the JSON files as the source of truth: copy what you learn from the trace
  into a scenario file, because `make eval-*` re-syncs the datasets from
  the files.

### How each tier actually runs (T2a, T2b, T3)

**One loop, two swappable parts.** Every tier runs the same function,
`run_scenario()` (`api/evals/harness.py`). It seeds a fresh database, then
asks a *customer driver* for the next message and sends it to the agent,
turn after turn, until the driver stops or `max_turns` is reached. Then it
runs the outcome checks. Only two things change between tiers:

| | Who plays the customer | Who plays the agent's model | Graded by |
|---|---|---|---|
| **T2a** scripted golden test | pre-written messages (`ScriptedCustomer`) | **fake model** that replays pre-written decisions (`ScriptedChatModel`) | outcome checks (pytest asserts) |
| **T2b** component eval | the scenario's `fixed_turns`, verbatim (`FixedTurnsDriver`) | **real model** (web chat's) | outcome checks only, with no judge |
| **T3** end-to-end eval | an LLM persona (`SimulatedCustomer`, gpt-4o-mini) | **real model** (web chat's) | outcome checks **+** the LLM judge |

Everything else is production code in all three: the system prompt, the
LangGraph agent loop, the real tools, and the database writes.

```python
# api/evals/harness.py: the shared loop (simplified)
async with isolated_session() as db:
    world = await seed_world(db, scenario)
    for _ in range(scenario.max_turns):
        message = await driver.next_message(scenario, result.turns)
        if message is None:            # the driver says the conversation is over
            break
        result.turns.append(await session.send(message))   # one real agent turn
    result.checks = await run_checks(db, scenario, world, ...)

# api/evals/experiment.py: the scenario file decides the driver
def driver_for(scenario):
    return FixedTurnsDriver() if scenario.fixed_turns else SimulatedCustomer()
```

#### What "component" means here

A component eval is **not** a unit test of a code module, and it is not a
check of the reply's wording either. The *component* is **one decision the
model makes at one step**: given these exact messages, does the real model
choose the right action? The real tools still run, and the check reads what
that action left behind (`tool_logs` and database rows). That makes the
grade independent of how the reply is phrased.

| Decision being tested | Component case | Fixed input | Pass when |
|---|---|---|---|
| **Escalation routing.** Hand off to a human, or not? | `pinned_no_escalation_on_vague_unhappy` | "hello I need help" → "I am not happy" | `handoff_to_human` is **not** called |
| | `component_out_of_scope_handoff` | a commercial walk-in freezer job | `handoff_to_human` **is** called; no booking |
| **Booking-mode compliance.** Stay inside the business's mode | `component_none_mode_no_time_question` | name, phone and problem in one message, `none` mode | no availability lookup, no booking, no stored time |
| **Intent → tool choice.** Pick the right tool for the request | `component_booking_link_intent` | "can I book online?" in `booking_link` mode | the owner's exact link appears in the chat |

What component evals do **not** test: whether a whole conversation reaches
the customer's goal, and tone or groundedness. Those are T3's job. Because
the input is fixed and there is no judge, a component eval is cheap
(about $0.02 a run) and nearly deterministic. The only variation left is the
model's own sampling, which is why it still runs 3 times and gates on a pass
rate.

A component case is just a scenario file with `fixed_turns`:

```json
{
  "id": "pinned_no_escalation_on_vague_unhappy",
  "tags": ["component"],
  "booking_mode": "calendar",
  "fixed_turns": ["hello I need help", "I am not happy"],
  "expected": [{"check": "tool_not_called", "tool": "handoff_to_human"}]
}
```

#### An end-to-end eval

An e2e scenario has no `fixed_turns`. It has a persona, a goal and facts,
and the simulated customer improvises from them:

```json
{
  "id": "calendar_reschedule",
  "tags": ["e2e"],
  "booking_mode": "calendar",
  "persona": "Ray Okafor, a homeowner with an AC repair already booked…",
  "goal": "Move the existing AC repair appointment to a LATER day…",
  "facts": {"name": "Ray Okafor", "phone": "425-555-0177", "…": "…"},
  "existing_booking": {"service": "AC Repair", "days_ahead": 1, "local_hour": 10},
  "expected": [
    {"check": "booking_rescheduled"},
    {"check": "tool_called", "tool": "reschedule_booking"},
    {"check": "tool_not_called", "tool": "create_booking"},
    {"check": "no_sms_sent"}
  ],
  "max_turns": 8
}
```

One run goes like this:
1. Seed a fresh database with Mike's HVAC and, here, Ray's existing booking.
2. The simulated customer (`api/evals/simulator.py`) gets a system prompt
   built from the persona, goal and facts, and writes its opening line.
3. The real agent replies, calling real tools along the way
   (`get_availability`, then `reschedule_booking`).
4. Steps 2 and 3 repeat. The customer stops by saying `<<DONE>>` once its
   goal is met, or after the agent answers its goodbye, or at `max_turns`.
5. The outcome checks read the database and `tool_logs`.
6. The judge (§5) scores the transcript, including each tool's exact
   output.
7. All of this repeats 3 times. The scenario passes the gate at 2 of 3.

#### The fake model in T2a

`ScriptedChatModel` (`api/tests/golden/scripted_model.py`) is a LangChain
`BaseChatModel` that ignores its input and returns the next pre-written
step each time the agent calls it. A step is either a fixed message or a
function that reads earlier tool results, for example to book the first
slot `get_availability` actually returned:

```python
class ScriptedChatModel(BaseChatModel):
    steps: list[Any]                     # AIMessage, or fn(messages) -> AIMessage

    def bind_tools(self, tools, **_):
        return self                      # the script already knows what to call

    def _generate(self, messages, ...):
        index = len(self._calls)
        self._calls.append(list(messages))       # tests can inspect what the agent sent
        if index >= len(self.steps):
            raise ScriptExhaustedError(...)      # the agent took more steps than scripted
        step = self.steps[index]
        message = step(messages) if callable(step) else step
        return ChatResult(generations=[ChatGeneration(message=message)])
```

It is swapped in by patching the one place the agent builds its model,
`graph._build_llm`, so the rest of the graph doesn't know the difference:

```python
# api/tests/golden/test_golden_scenarios.py
model = ScriptedChatModel(steps=[
    call_tools(tool_call("create_lead", ...), tool_call("get_availability", ...)),
    say("I have a few Tuesday afternoon openings. Does the first one work?"),
    _book_first_slot,                    # reads the real slot, calls create_booking
    say("You're booked. See you Tuesday!"),
])
result = await run_scenario(scenario, ScriptedCustomer([...]), llm_factory=lambda: model)
# run_scenario → _model_override → patch.object(graph_module, "_build_llm", lambda model=None: llm_factory())
```

The same scenario files and the same checks back T2a and the live evals.
So when a scripted *wrong* decision (for example, escalating on "I am not
happy") makes its check fail, that proves the check would catch the same
mistake from the real model.

---

## 4. Why end-to-end evals are non-deterministic, and how they stay measurable

A real customer never types the same sentence twice, and neither does the
model. If we pinned exact transcripts, every harmless rewording would
"break" the eval, and the eval would only prove the agent handles one exact
sentence. So we let the conversation vary and pin down everything else:

- **Scenarios, not transcripts.** The customer's facts and goal are fixed.
  The simulated customer (`api/evals/simulator.py`, gpt-4o-mini at
  temperature 0.7) phrases things differently every run. It reveals facts
  only when asked, and says `<<DONE>>` when its goal is met.
- **Deterministic outcome checks.** However the chat went, the database has
  to end up right.
- **A rubric judge** for what the database can't show (tone, groundedness,
  rule-following). Each score comes with a one-sentence justification.
- **Rates over N runs, not single runs.** Each scenario runs 3 times; the
  gate is a pass rate (default ≥ 2/3), set per scenario in its JSON.
- **The same customer model in every arm.** When we compare two agents
  (e.g. OpenAI vs Anthropic), the simulated customer and the judge stay
  the same, so only the agent changes.

Every run starts on a **fresh throwaway database** (in-memory SQLite, the
same setup the unit tests use), seeded with a fixed copy of Mike's HVAC:
services, prices, hours, two technicians and the knowledge base
(`api/evals/fixtures.py`). No run can see another run's data. The dev and
prod Postgres databases are never touched.

**Evals can't contact anyone.** Every SMS path, including owner alerts, is
intercepted and recorded rather than sent. The Twilio credentials are
blanked as a second layer, and the golden tests prove no request reaches
Twilio (`api/evals/harness.py`). The only network calls are to the AI
providers and LangSmith.

---

## 5. The judge

`api/evals/judge.py`. It grades one finished conversation on five criteria,
1 (very poor) to 5 (excellent), each with a one-sentence justification:

| Criterion | What it means |
|---|---|
| `task_success` | Did the customer get what they came for, or an honest next step? |
| `groundedness` | Every price, hour, policy or link is backed by the business config or knowledge base, and every "I booked / cancelled / texted / escalated" matches a tool that really succeeded. |
| `booking_mode_compliance` | Followed the rules for this business's booking mode (e.g. in no-booking mode, never asks for a time). |
| `tone` | Warm, professional, calm. |
| `conciseness` | Chat-sized messages, one question at a time. |

What the judge is given, so it grades against facts rather than vibes: the
exact system prompt the agent saw (services, prices, hours, mode rules), the
knowledge base, the scenario's goal, and every tool call that ran, tagged
with the turn it ran in.

**Why a different model family.** The phone agent runs on OpenAI, web chat on either, and
the judge on Anthropic: `JUDGE_MODEL` in `evals/judge.py`, Claude Sonnet 4.6. It's
pinned there, not read from the agent's settings, so changing the agent's model
doesn't change the grader.
Models tend to prefer outputs that look like their own ("self-preference
bias"), so a cross-family judge is the standard mitigation. Caveat: in the
OpenAI-vs-Anthropic comparison experiment, the Anthropic arm is judged by
its own family. We keep the judge fixed so the two arms are comparable,
and note the bias when reading that arm.

**Who pays.** Grading used to be most of an eval's cost. When the `claude` CLI is signed
in to a Claude subscription, the judge runs there instead (`evals/subscription_judge.py`):
same model, prompt and answer format, no API cost. `--judge api` forces the API key; CI has no
CLI, so it uses the API. If the subscription hits a usage limit, those runs fail with a
judge error instead of quietly billing the API.

**How far to trust it today.** `tests/golden/test_judge_sanity_live.py`
checks the floor: on six synthetic transcripts with obvious verdicts, the
judge passes the good ones and fails each bad one *on the right criterion*
(an invented price fails groundedness, asking for a time in no-booking mode
fails compliance, claiming a booking no tool made fails groundedness, a rude
reply fails tone). It passes 6/6. Building it showed the judge is **strict
and literal**: it read the agent's own system prompt and marked a "good"
transcript down for skipping a step that prompt asks for. That's useful,
but it means judge scores reflect the prompt's rules, not only common sense.

**Real calibration (next step):** David hand-labels ~20 real transcripts
(pass/fail plus 1–5 per criterion). We then measure agreement with the
judge, per criterion, adjust the rubric wording where they disagree, and
re-measure. Until then, treat judge scores as a strong signal, not ground
truth. The outcome checks are the hard gate.

---

## 6. Running it

All commands run from `api/`.

| What | Command | Cost |
|---|---|---|
| Unit + scripted golden tests (T1 + T2a) | `make test` | free |
| Live chat smoke test, component evals, judge sanity | `uv run pytest -m live_llm` (`EVAL_REPETITIONS=1` for a quick pass) | ~$0.50 |
| Component evals as a LangSmith experiment (T2b) | `make eval-component EVAL_ARGS="--all --budget-usd 1"` | ~$0.25 for 4 × 3 runs |
| End-to-end evals as a LangSmith experiment (T3) | `make eval-e2e EVAL_ARGS="--all --budget-usd 6"` | ~$6 for 10 × 3 runs |
| One scenario, one run | `uv run python -m evals.run_langsmith e2e --scenario calendar_cancel --reps 1 --budget-usd 1` | ~$0.20 |
| Compare providers | `make eval-e2e EVAL_ARGS="--all --provider openai --reps 1 --budget-usd 4"`. Without `--provider`, evals run Claude, as production web chat does | gpt-4o: ~$0.10 per run plus grading |
| What paid tests have cost | `make eval-costs` | free |

**The eval command refuses to start** without naming what to run (`--scenario <id>` or
`--all`) and a spending cap (`--budget-usd`). Run only the scenarios your change could
break, and after a failure rerun only what failed.

**Shared cost log.** Every eval adds what it cost to `~/.avansa/eval-costs.jsonl`, outside
the repo so all worktrees share it; `make eval-costs` adds it up by day and branch. Not
counted: the `live_llm` tests that don't use the eval harness (the chat smoke test and the
judge sanity check).

Useful flags (`EVAL_ARGS="…"` with make): `--reps N`, `--scenario <id>`
(repeatable) or `--all`, `--budget-usd X` (required; stop launching runs past
this estimated spend), `--max-concurrency N`, `--backend local` (no LangSmith; same scoring,
tracing off), `--no-judge`, `--no-gate`.

Each run prints a summary table and writes a markdown report plus raw
outcomes (JSON, with every transcript) to `api/evals/results/`
(gitignored). The command **exits 1 if any scenario is below its
`min_pass_rate`**. That's the gate CI uses.

Costs are estimated from token usage (`api/evals/cost.py`, list prices).
The provider dashboards are the source of truth for billing.

**CI.** `.github/workflows/ci.yml` runs T1 + T2a on every push (no API keys,
no cost). `.github/workflows/evals.yml` runs `make eval-component` and
`make eval-e2e` on demand from the Actions tab ("Run workflow", with a
repetitions input). The nightly schedule was turned off on 2026-09-30 to save
cost; `docs/BACKLOG.md` #36 plans path-filtered runs on `main` plus a weekly
run. It fails if the gate fails and
uploads the reports as an artifact. It needs three repository secrets:
`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `LANGCHAIN_API_KEY`.

---

## 7. Seeing results in LangSmith

Three LangSmith ideas map onto ours:

| LangSmith | Ours |
|---|---|
| **Dataset** (`avansa-golden-component`, `avansa-golden-e2e`) | the golden set, one example per scenario. A synced copy of the JSON files, keyed by scenario id; re-synced on every run, so don't edit it in the UI. |
| **Experiment** | one `make eval-*` run: every scenario × N repetitions, with scores. Named `<suite>-<model>-p<prompt hash>-<suffix>`, e.g. `e2e-gpt-4o-p48cf7ef4-…`. |
| **Trace** | one run of one scenario: the simulated conversation, every agent turn (`chat_turn`), each model call and tool call inside it, with timings and token counts. |

**To look at an experiment:** the run prints a link at the start ("View the
evaluation results for experiment …"). Or in LangSmith go to **Datasets &
Experiments** → pick `avansa-golden-e2e` → **Experiments** tab. Each
experiment row shows its averages. Open it to see one row per scenario run
with these feedback columns:

- `passed` — 1/0, the verdict for that run;
- `check.<name>` — each outcome check, 1/0, with the found value as a comment;
- `judge.<criterion>` — 1–5, with the judge's justification as a comment;
- `turn_latency_max_ms`, `turns`, `cost_usd`;
- experiment-level summary: `pass_rate`, `turn_latency_p50_ms`,
  `turn_latency_p95_ms`, `total_cost_usd`.

Experiment **metadata** records what was tested: `model`, `provider`,
`prompt_hash` (a hash of the prompt template *and* every tool description,
because tool descriptions are prompt too), `git_sha`, `judge_model`,
`simulator_model`, `repetitions`. Click a row to open the full trace.

**To compare two experiments** (the "did my prompt change help?" view): on
the dataset's **Experiments** tab, select two or more experiments and click
**Compare**. Each row is a scenario and each column group an experiment.
Runs that got worse on any score than the *source* experiment (the first one
selected; change it with **Set as source experiment**) are highlighted
**red**, and improvements **green**. You can switch between Compact, Full
and Diff views and filter by feedback, latency or metadata.

**Reading a single conversation's trace:** open a row → the trace tree shows
`AsyncTarget` (the whole scenario run) → each `chat_turn` → the `agent` step
(model call, with the exact prompt and token counts) → `tools` (each tool
with its inputs and outputs). The judge call appears there too.

Production chat traces (not evals) go to the `LANGCHAIN_PROJECT` project
(`avansa-dev` / `avansa-prod`), tagged with `business_id` and
`conversation_id` metadata so you can filter by tenant
([OPERATIONS.md §4](OPERATIONS.md)).

---

## 8. Latency

**What we measure, and where:**
- **Per agent turn, in evals:** wall-clock time of `run_chat_turn` for every
  customer message, reported per run (`turn_latency_max_ms`) and per
  experiment (`turn_latency_p50_ms`, `turn_latency_p95_ms`). This is what the
  comparison view compares.
- **Per turn, in production:** `run_chat_turn` logs `duration_ms` on the
  `agent.chat_turn_complete` line, with the turn's token counts
  (`model_calls`, `input_tokens`, `cached_input_tokens`, `output_tokens`).
- **Breakdown from traces:** `uv run python scripts/latency_report.py
  [--project <name>] [--hours 24] [--business-id <uuid>]` reads LangSmith
  spans and prints p50/p95/max for the whole turn, each model call, each
  tool, and tool calls per turn. No database table is needed, because
  LangSmith already times every span.
- **Voice:** calls run inside Vapi, so voice latency (time to first word,
  speech synthesis) is measured in Vapi's call analytics, not here. The part
  of the voice path we control is the tool webhook, which appears in the
  latency report as `vapi_tool:<name>` spans.

**Important caveat — the OpenAI rate limit.** The OpenAI organization's
gpt-4o limit is **450,000 tokens per minute** (error message, 2026-12-13; it was
30,000 on 2026-09-30). One model call sends about 3,600–4,900 tokens, so one
conversation at a time fits, but several at once can use up the limit that
production shares. When that happens the SDK quietly waits and retries. Eval turn latencies are therefore
**inflated by throttling**; they are not what an unthrottled production turn
costs. The same limit applies to the whole organization, production
included. See "Known gaps".

Tonight's numbers are in `tasks/eval-run-summary.md`.

---

## 9. Known gaps and next steps

- **Judge calibration against human labels.** Hand-label ~20 transcripts and
  measure agreement (above). The judge is sanity-checked, not calibrated.
- **Small N.** 3 repetitions per scenario gives a coarse rate; one flaky
  run moves a scenario by 33 points. Raise N for decisions that matter
  (e.g. before shipping a prompt change), or add more scenarios per flow.
- **Voice-path evals.** The golden set runs the web-chat path. Voice runs
  in Vapi with the same tools but its own prompt copy and a faster model.
  Next: replay Vapi transcripts (we store them for 7 days) as component
  cases, and eval the voice model on the same scenarios.
- **Production outcome metrics.** Roll up booking-completion rate, handoff
  rate and tool calls per conversation from `tool_logs` as a live quality
  signal (OPERATIONS §4, layer 6).
- **Rate limit.** Raise the OpenAI usage tier (the Limits page in the
  OpenAI dashboard shows the current tier and what unlocks the next), or cut
  tokens per turn (prompt size, prompt caching). This affects production
  latency as well as evals.
- **Knowledge search in evals** uses the no-embedding path (SQLite has no
  pgvector), so it returns the whole small knowledge base rather than
  ranked chunks. Groundedness is still judged. Retrieval *ranking* quality
  isn't evaluated yet (see §10, "Knowledge-search confidence").

---

## 10. Knowledge-search confidence (a gate we measured and did not ship)

**The idea.** `search_knowledge` returns the top 5 chunks by cosine
similarity however weak they are. A weak match tempts the model to improvise
an answer. A confidence gate would return "no confident match — ask a
clarifying question or offer a follow-up" when nothing is similar enough.

**The measurement** (`api/scripts/calibrate_knowledge_threshold.py`,
read-only against the dev DB's real embedded knowledge bases, 2026-09-30).
Top-1 cosine similarity per question, for three businesses (Mike's HVAC,
NuMe Aesthetics, Sunrise Dental):

| Question type | n | min | median | max |
|---|---|---|---|---|
| **Covered** by the KB ("Do you offer financing?") | 19 | 0.296 | 0.527 | 0.690 |
| **Plausible but not covered** ("What warranty do you give?") | 14 | 0.259 | 0.384 | 0.481 |
| **Off-topic** ("Do you sell pizza?") | 8 | 0.068 | 0.210 | 0.339 |

**The result: the ranges overlap, so no single threshold works.** Mike's HVAC's
"Do you offer financing?" (answered by the KB) scores 0.316, and "Is there a
senior discount?" (also answered) scores 0.296. Meanwhile "What warranty do
you give on repairs?" (not answered) scores 0.412, and the dental practice's
"Do you offer Invisalign?" (not answered) 0.481. Any cutoff would either block
real answers (financing is part of the `knowledge_question` scenario) or pass
questions the KB can't answer. Levels also differ by business: the large
dental KB scores higher across the board. **So the gate was not shipped**,
following the rule "don't guess a threshold".

**Why, and the fix.** Chunks are ~500 characters, so one chunk mixes
several facts and a single-fact question matches it weakly. Re-scoring Mike's
HVAC with **sentence-sized chunks** (in memory, no DB writes) separates the
categories cleanly: covered min **0.540** vs not-covered max **0.483** (off-topic
max 0.371). Next step: smaller chunks (or sentence windows) at ingestion →
re-embed → re-run the calibration → ship the gate at the measured midpoint,
per business if levels still differ. Until then, the agent's grounding relies
on the prompt ("don't invent") and is *measured* by the judge's groundedness
score and the `out_of_knowledge_question` scenario.

---

## 11. Decisions and assumptions (2026-09-30)

Choices made while building this, so none of them are surprises:

- **Where the "no real LLM in unit tests" guard sits:** on the provider
  chat-model classes' network methods, not on `graph._build_llm`, because
  `sentiment.py`/`summarize.py` import `_build_llm` by name and
  `test_llm_provider.py` legitimately builds real model objects.
- **Unit tests no longer send traces to LangSmith.** `api/.env` turned
  tracing on for every test run, which spent the monthly trace quota and
  buried real traces in test noise.
- **Prompt hash = template + tool descriptions, not the rendered prompt**,
  because the rendered prompt contains today's date and would change daily.
- **Booking-link scenarios check "the exact link reached the customer",
  not "`send_booking_link` was called".** In web chat the prompt used to
  allow both pasting the link and calling the tool (finding F7), and the
  judge marked the agent down whichever it picked. Web chat now has one
  path: paste the link from the prompt (the tool only returns the same URL,
  and `create_lead` records that the link was shared). Voice still texts it
  with the tool.
- **Eval-only retries.** Evals build the production agent model with a
  larger rate-limit retry budget (8 instead of 2). Model, prompt and
  sampling are unchanged; this only stops runs from dying of HTTP 429.
- **Concurrency 1** for eval runs, because of the rate limit.
- **A run that dies of a rate limit is rerun, not scored.** An HTTP 429 that
  outlasts the retries says nothing about the agent, so that repetition is
  rerun from scratch after a one-minute pause (up to 2 times; the report's
  `rate_limit_reruns` shows how often). If it still fails, it counts as a
  failure, so a broken provider can't make the gate pass.
- **The simulated customer says goodbye once.** gpt-4o-mini often ignored
  its stop rule and kept trading "thanks!" / "you too!" lines, and the judge
  then marked the agent down for repeating its farewell. Now, once the agent
  has replied to a short thank-you or goodbye (no question, no new details),
  the conversation ends. Real customers sometimes thank twice, so this
  slightly flatters conciseness; it's a known trade-off.
- **The judge sees the whole conversation the agent saw**, including the
  seeded history of a returning customer (their earlier booking exchange).
  Without it, the judge called the agent's use of the customer's name
  "invented", which failed good cancel and reschedule runs. Same lesson as
  the SQLite bugs below: a grader with less context than the agent will
  blame the agent for its own blind spot.
- **The judge grades outcomes, not the path.** When two tools can reach the
  same result (a corrected phone number saved by `create_lead` before any
  record exists, or by `update_customer_contact` after), either one counts.
- **The eval business is a fixed copy of Mike's HVAC**, not the dev seed,
  so scores only move when the agent changes, not when demo data does.
- **Cost figures are estimates** from token counts × list prices, with repeated
  input billed at the provider's lower cached price (since 2026-12-13; older
  figures in this doc charged full price for it, so they are too high).
- **The eval database must behave like Postgres where the app depends on
  it.** Reading tonight's transcripts turned up two places where SQLite
  didn't, and both would have silently skewed the scores:
  1. SQLite returned timezone-naive datetimes, so a 10:00 AM Pacific booking
     was described to the agent as "5:00 PM". Fixed with a UTC-aware
     datetime type in `api/evals/isolated_db.py`.
  2. SQLite stored UUIDs without dashes, so `search_knowledge`'s raw SQL
     found no knowledge base at all. Every eval ran "without a KB", and the
     agent was told to use its general knowledge. Fixed by storing dashed
     UUIDs.
  Both have regression tests, and the unit suite uses the same layer. The
  lesson for any eval harness: **read transcripts, not just scores.** Both
  bugs looked like agent mistakes until the transcript showed the agent
  had been fed wrong data.
