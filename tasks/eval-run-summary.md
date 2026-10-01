# Eval harness overnight run — summary (2026-09-30)

Branch **`eval-harness`** (not pushed), 16 commits on top of `main`. The
plain-language explainer for the interview is
**[docs/EVALS.md](../docs/EVALS.md)**. Start at §1 "The 60-second version".

---

## 0. Morning follow-up (2026-09-30, branch `fix/eval-findings`)

David asked for the findings fixed and the nightly gate made green. What changed,
and what each nightly-equivalent run (component + e2e, N=3, concurrency 1)
showed:

| run | e2e pass | gate | what it taught us |
|---|---|---|---|
| last night (before fixes, N=2) | 12/20 (60%) | FAIL | findings F1–F10 |
| after agent fixes | 24/30 (80%) | FAIL (cancel 1/3) | judge didn't see a returning customer's earlier chat, so called her name "invented" |
| + history in judge transcript | 23/30 (77%) | FAIL (cancel, reschedule, booking_link 1/3) | judge graded the seeded "You're all set" line as a fake confirmation; judge saw only tool-log summaries, not the text tools returned; F7 prompt change backfired |
| + labeled history, verbatim tool returns, F7 reversed | 27/30 (90%) | FAIL (booking_link 1/3) | web-chat rule said "no need to ask for a phone" but also "call create_lead"; agent shared the link and left no lead |
| + booking-link chat rule: share the link, then ask name/number | **29/30 (97%)** | **PASS** (component 12/12) | final: `e2e-gpt-4o-pfd82a32a-a3fcc245` |

**Agent fixes** (each with a regression test that fails on the old code):
F2 tenant check in `update_lead_intake`; F3 no false "confirmation will be
sent"; F4 knowledge-search text forbids guessing and backs any follow-up offer
with a recorded handoff; F5 repeat handoffs don't re-text the owner (one extra
alert when a callback number first arrives); F6 no stored time in `none` mode by
any tool; F7 one web-chat path (paste the link); F8 reschedule hands over to a
free technician; F9 every `create_booking` refusal writes an audit row; "later
than Thursday" / "later this week" now mean the days after (it used to re-offer
the same day); the no-number handoff text asks for a number first. F10 is
already mitigated by the existing fallback. F1 (OpenAI tier) is account-level.

**Harness fixes** (the judge and simulator were wrong, not the agent): runs that
die of a 429 are rerun, not scored; the simulated customer says goodbye once;
the judge grades outcomes, not which tool; the judge sees the seeded history
(labeled context-only) and the exact text each tool returned. Details in
`docs/EVALS.md` §11.

Morning eval spend: about $14.50 estimated (six full or partial runs), on top of
last night's ~$8. One run still fails at N=3 now and then (calendar_reschedule
was 2/3 in the final run), so an occasional red night is expected noise;
two red nights in a row is a real regression.

No Vapi redeploy is needed: the voice prompt renders byte-identical and no tool
signature changed; tool return texts are server-side.

## 1. Status per item

| Item | Status | Commit(s) | One line |
|---|---|---|---|
| #1 Stop unit tests calling the real LLM | ✅ done | `7c9bfe9` | `test_api_chat.py` stubs the agent; a conftest guard fails any unit test that reaches OpenAI/Anthropic; `live_llm` marker excluded by default; CI no longer ignores the chat tests. Unit tests also stopped sending LangSmith traces. |
| #2 Golden set + T2a + T2b | ✅ done | `78d4776`, `41e9364`, `e50c66a`, `48d2ae0` | 14 JSON scenarios (10 e2e, 4 component) with one schema; deterministic outcome checks; a scripted fake model drives the real graph/tools/DB in CI; live component evals gated on a pass rate. |
| #3 Simulator + judge + LangSmith | ✅ done | `88e668c`, `1c2f177`, `3872324`, `2c4efe7` | gpt-4o-mini customer persona; Claude Sonnet 4.6 judge (5 criteria, 1–5); `make eval-component` / `make eval-e2e` upsert datasets and run `aevaluate` with N repetitions, a spend cap and a pass-rate gate; comparison experiment run. |
| #6 Latency | ✅ done | `aa7095a`, `8dcccde` | `scripts/latency_report.py` (turn / LLM / per-tool p50/p95 from LangSmith spans); `duration_ms` on the chat-turn log line; turn-latency p50/p95 per experiment. |
| #7 CI gate | ✅ done (not run: no push) | `4c7ba59` | `.github/workflows/evals.yml`: nightly + manual, Python 3.12/uv, fails below `min_pass_rate`, uploads reports. YAML validated; the exact `make` commands were run locally. **Needs 3 repo secrets (below).** |
| Docs | ✅ done | `8b269f6`, `8dcccde` | `docs/EVALS.md` (new); OPERATIONS §4 layers 3–5 → ✅; ARCHITECTURE, both READMEs, `.env.example` updated. |
| #4 Production conversation → scenario | ✅ done | `f66b21c` | `scripts/conversation_to_scenario.py`: read-only, tenant-checked, redacts name/phone, empty `expected` so the loader refuses it until a human fills it in. Tried on a real dev conversation. |
| #5 Retrieval confidence gate | ⚠️ measured, **gate not shipped** | `e50c66a` | Calibrated on 3 real KBs: covered vs uncovered questions **overlap** (0.296 vs 0.481), so no safe single threshold. The plan says "don't guess", so no gate. Sentence-sized chunks do separate (0.540 vs 0.483), which is the path forward. Out-of-knowledge scenario added. |
| Summary | ✅ this file | — | |

Also committed: `tasks/lessons.md` L23, plus the plan file.

---

## 2. Numbers

**Tests:** 557 passed / 2 skipped before → **637 passed / 2 skipped** after
(same on Python 3.12, which CI uses, and 3.14). Default runs make **zero**
real LLM calls (before: the chat tests called gpt-4o on every run). Lint is
not worse than `main`: ruff errors 400 → 398, unformatted files 59 → 59,
mypy 28 → 28.

**Component evals (T2b)** — `component-gpt-4o-p48cf7ef4-0b6cac95`, N=3:
**12/12 runs (100%)**, gate PASS. Includes the pinned over-escalation
regression ("hello I need help" → "I am not happy" must NOT hand off): **3/3**.

**End-to-end evals (T3), final clean run** — `e2e-gpt-4o-p48cf7ef4-4ce25615`,
gpt-4o, 10 scenarios × **N=2** (reduced from 3 to stay in budget after
reruns, see §7), $2.17:
**12/20 runs passed (60%)**, gate FAIL (5 scenarios below 2/2).

| Scenario | Pass | What failed |
|---|---|---|
| booking_link_web_chat | 2/2 | — |
| calendar_booking_happy_path | 2/2 | — |
| calendar_cancel | 2/2 | — |
| knowledge_question | 2/2 | — |
| preferred_time_capture | 2/2 | — |
| calendar_reschedule | 1/2 | offered same-day slots when asked for a later day (judge) |
| phone_change_mid_conversation | 1/2 | a tool error was followed by "everything's updated" (judge) |
| none_mode_message_taker | 0/2 | **stored `preferred_time` in no-booking mode** (outcome check) |
| out_of_knowledge_question | 0/2 | **invented a repair warranty** (judge: groundedness 2) |
| out_of_scope_handoff | 0/2 | escalated 5× in one chat; looping goodbyes (judge: conciseness) |

Mean judge scores (1–5): task success 3.6 · groundedness 3.35 · booking-mode
compliance 4.0 · tone 4.6 · conciseness 3.7.

**Comparison experiment** — the same agent code with `LLM_PROVIDER=anthropic`
(Claude Sonnet 4.6), N=1, on 6 scenarios, $1.18:
`e2e-claude-sonnet-4-6-p48cf7ef4-b0e97690`: **6/6 passed**, where gpt-4o
passed **5/12** on those same 6. The biggest differences, verified by
reading the transcripts rather than trusting the judge:
- out-of-KB question: Claude said *"I don't see a membership or maintenance
  plan listed… I wouldn't want to guess"*, where gpt-4o invented a warranty (F4);
- no-booking mode: Claude did **not** store the time the customer volunteered
  (a deterministic check), where gpt-4o did (F6).
Caveats: N=1, and in this arm the judge is the same model family as the agent.
Claude turns are also ~2× faster (below), partly because gpt-4o is throttled
(F1). **This is a signal worth a proper N=3 run, not a decision.**

**Latency** (from LangSmith spans via `scripts/latency_report.py`):

| | turn p50 | turn p95 | LLM call p50 | LLM call p95 |
|---|---|---|---|---|
| gpt-4o (final e2e, 92 turns) | 9.1 s | 22.7 s | 7.4 s | 11.3 s |
| Claude Sonnet 4.6 (e2e arm) | 4.3 s | 9.7 s | 2.3 s | 5.4 s |

Tools are milliseconds (`create_booking` ~0.9 s). **The gpt-4o numbers are
inflated by rate limiting**: the OpenAI org is capped at 30,000 tokens/min
for gpt-4o, and one turn can use more than that (see Findings F1).

**LLM spend tonight:** about **$8.00** estimated. $5.36 was recorded by the
harness across all experiment reports. About $2.60 more was not recorded:
judge sanity checks, runs I stopped to fix the harness, smoke tests. That's
under the ~$10 cap, and I stopped live runs there. The provider dashboards
are the source of truth.

---

## 3. LangSmith links

- **Datasets:** `avansa-golden-e2e`, `avansa-golden-component` (Datasets & Experiments).
- **Final e2e experiment (gpt-4o):** `e2e-gpt-4o-p48cf7ef4-4ce25615` —
  https://smith.langchain.com/o/1b699c58-9978-402f-a5cd-b03f4364236b/datasets/f4c44b76-2315-4bee-8dcc-e41e769dd772/compare?selectedSessions=80fe6631-1f94-4a2b-b934-e9590fa019b9
- **Component experiment:** `component-gpt-4o-p48cf7ef4-0b6cac95` —
  https://smith.langchain.com/o/1b699c58-9978-402f-a5cd-b03f4364236b/projects/p/d83682b5-0396-4a53-87c8-62ac8e4fb386
- **Claude Sonnet 4.6 arm:** `e2e-claude-sonnet-4-6-p48cf7ef4-b0e97690` —
  https://smith.langchain.com/o/1b699c58-9978-402f-a5cd-b03f4364236b/projects/p/8248c186-3cf1-473b-8144-025e4833debf
- **Comparison (gpt-4o vs Claude):** this link tries to preselect both
  experiments:
  https://smith.langchain.com/o/1b699c58-9978-402f-a5cd-b03f4364236b/datasets/f4c44b76-2315-4bee-8dcc-e41e769dd772/compare?selectedSessions=80fe6631-1f94-4a2b-b934-e9590fa019b9,8248c186-3cf1-473b-8144-025e4833debf
  If it opens only one, use the UI: Datasets & Experiments →
  `avansa-golden-e2e` → Experiments → tick `…-4ce25615` and `…-b0e97690` →
  **Compare**. Only the 6 scenarios both ran appear side by side.
- Older experiments from tonight (smoke runs, runs before the harness fixes)
  are also in the dataset's Experiments tab. Ignore anything created before
  `…-4ce25615`, or delete it.
- Also safe to delete: the tracing project `avansa-eval-probe` (a
  connectivity check).

---

## 4. Findings (what the evals exposed; fixed the next morning, see §0)

Ordered by severity. File references are for whoever fixes them.

**F1 — OpenAI rate limit is org-wide and tiny (affects production).**
Response headers: gpt-4o **30,000 TPM / 500 RPM**. One chat turn sends ~9k
tokens per model call and makes 2–4 calls, so a single conversation can hit
the limit, and the SDK silently waits and retries. This is where the 9 s p50
turns come from. Production shares the org limit, so a few concurrent web
chats would throttle each other. *Fix:* raise the usage tier (OpenAI
dashboard → Limits shows the tier and what unlocks the next); longer term,
trim/cache the prompt.

**F2 — Tenant-isolation gap in `update_lead_intake`** (`api/app/agents/tools/lead_tools.py`,
`db.get(Lead, UUID(lead_id))`). It loads and updates whatever lead id the
model passes, with **no check that the lead belongs to the current
business**. Violates CLAUDE.md principle 4. A hallucinated UUID is
harmless in practice, but a prompt-injected one isn't. *Fix:* check
`lead.business_id == current business`, and fall back to the conversation's
lead like `create_booking` does (L9). The phone-change transcript shows the
second half: the model passed a malformed id and the tool errored.

**F3 — False promise after every booking** (`booking_tools.py:1433`).
`create_booking` returns "…A confirmation will be sent to the customer."
Nothing sends one (only the owner is alerted), and the agent repeats it:
*"You'll receive a confirmation soon."* The judge can't catch this, because
the tool output itself vouches for it. Trust P0. *Fix:* one line of tool
output. No Vapi redeploy needed.

**F4 — Invented facts when the KB has no answer** (out_of_knowledge 0/2).
> CUSTOMER: …what warranty comes with your repairs?
> AGENT: We don't have a yearly maintenance membership plan at the moment.
> As for our repairs, we provide a warranty that covers parts and labor…

Neither claim is in the KB or business config. Related:
`search_knowledge`'s empty-result text tells the model **"Use your general
knowledge and the service catalog"**, which is an invitation to improvise.
*Fix:* change that text to "don't guess; offer a follow-up", and ship #5's
gate once chunking is smaller (EVALS §10).

**F5 — Repeated escalations spam the owner** (out_of_scope 0/2).
`handoff_to_human` ran **5 times** in one conversation, once per "thanks /
bye" exchange. Each call re-flags the conversation and **texts the owner** when
alerts are on. *Fix:* make the handoff idempotent per conversation (skip the
alert if one is already `needs_review`), and stop the agent from re-escalating
on pleasantries. (My simulator kept replying after its goal was met, which
exaggerated the loop. Real customers do this too.)

**F6 — No-booking mode stores a time** (none_mode 0/2).
The customer volunteered "sometime next week"; the agent passed
`preferred_time="next week"` to `create_lead` and promised to "schedule the
furnace repair for next week". `create_lead` exposes `preferred_time` in
every mode; only its docstring says not to use it. *Fix:* drop the argument
from the none-mode schema, or ignore it server-side in none mode.

**F7 — Booking-link prompt contradicts itself** (`concierge.j2` l.86 vs
l.122–125). The tools section says `send_booking_link` is the "primary way";
the web-chat rules say to paste the URL from the prompt. gpt-4o pastes, so
there's no `tool_logs` audit row for the share. Scenarios now check "the
exact link reached the customer". Pick one path.

**F8 — Reschedule keeps the original technician** even when the chosen slot
was offered under another one (offered "with Carlos", booked "with Mike").
It only succeeded because Mike was also free. Also offered same-day slots
when the customer asked for a later day.

**F9 — `create_booking` refusal leaves no audit row.** The "already has an
active appointment" early return (`booking_tools.py` ~l.1242) writes no
`tool_logs` row (L9 rule 4).

**F10 — The L9 id mix-up still happens.** gpt-4o passed a `provider_id` as
`lead_id` to `create_booking`; the tool's fallback recovered it.

**Eval-harness bugs I found and fixed tonight** (the transcripts gave them
away; details in EVALS §11): SQLite returned naive datetimes (the agent was
told "5:00 PM" for a 10:00 AM booking), and SQLite stored UUIDs without
dashes, so **knowledge search found nothing in every eval**. Both are fixed
with regression tests. Every result in this file is from after those fixes,
except where marked.

---

## 5. David must do

1. **Add 3 GitHub repo secrets** for `evals.yml`: `OPENAI_API_KEY`,
   `ANTHROPIC_API_KEY`, `LANGCHAIN_API_KEY` (Settings → Secrets and
   variables → Actions).
2. **Review and merge `eval-harness`** (`git log main..eval-harness`).
   Nothing is pushed.
3. **OpenAI usage tier** (F1): check the Limits page; this affects production.
4. **Decide on the fixes for F2–F6.** None are applied. F3 and F4's text
   are tool-output changes (no Vapi redeploy). F2 is a security fix. F6 changes
   a tool schema (needs `make deploy-vapi`).
5. **`docs/BACKLOG.md` updates** (not edited, per the plan; it has your
   uncommitted changes):
   - Mark done: "golden set / eval harness" (OPERATIONS layers 4–5), "stub
     `run_chat_turn` in `test_api_chat.py`" (CI no longer ignores it),
     LangSmith tracing A2 (already shipped 2026-09-27, if still open).
   - Add: F1–F10 above; "calibrate the judge with ~20 hand-labelled
     transcripts"; "smaller KB chunks → re-run calibration → ship retrieval
     gate"; "voice-path evals from Vapi transcripts"; "production outcome
     metrics from `tool_logs`".
6. **LangSmith card:** thanks for adding it. The unit suite no longer sends
   traces, but dev chat and nightly evals do.

---

## 6. Interview demo script (3 min)

Open in this order:

1. **A chat → its trace** (30 s). In LangSmith, open the final e2e experiment
   → any `calendar_booking_happy_path` row → the trace tree: the simulated
   customer's turns, each `chat_turn`, the model call, the tools (`create_lead`,
   `get_availability`, `create_booking`) with inputs/outputs and timings.
   *"Every turn is traced with tenant metadata; this is the same code path
   production runs."*
2. **The e2e experiment** (45 s). Experiment view: one row per scenario run,
   columns `passed`, `check.*` (hard outcome checks), `judge.*` (1–5 with
   justification), latency, cost. Open **out_of_knowledge_question**: the
   agent invented a warranty; the judge caught it (groundedness 2) with a
   one-line reason. *"Outcome checks are deterministic; the judge covers what
   a database can't."*
3. **The comparison view** (45 s). Datasets & Experiments →
   `avansa-golden-e2e` → Experiments → select the gpt-4o and Claude runs →
   **Compare**. Red = regressed vs the source, green = improved. Point at
   latency: the same scenarios, one agent 2× faster at the LLM layer. Caveat
   up front: Claude is judged by its own family in that arm.
4. **The pinned regression** (30 s). Component experiment →
   `pinned_no_escalation_on_vague_unhappy`: 3/3. *"A real production bug —
   'I am not happy' escalated and told the customer to wait a day — is now a
   fixed-input test that runs nightly."*
5. **The repo** (30 s). `api/evals/scenarios/*.json` (a scenario is ~20 lines:
   persona, goal, facts, expected), `docs/EVALS.md` §1.

**Talking points:**
- **Tests vs evals.** Tests ask "is our code right?": deterministic, free,
  every commit. Evals ask "does the model behave?": statistical, cost
  money, nightly. Mixing them gives flaky tests and weak evals. We even have a
  guard that fails any unit test that reaches a real model.
- **Scenarios, not transcripts.** Fix the persona, goal and expected outcome;
  let the wording vary. A simulated customer (a cheap model at temperature
  0.7) plays the persona. The outcome is asserted deterministically on DB rows
  and the tools' own audit log.
- **Rates, not pass/fail.** Each scenario runs N times; the gate is a pass
  rate per scenario (e.g. ≥ 2/3). One lucky run proves nothing.
- **A judge from a different model family**, graded against the actual
  config the agent saw, with the tool calls tagged by turn. It's
  sanity-checked on obvious good/bad transcripts (6/6); **real calibration =
  ~20 hand labels and measured agreement** (not done yet — say so).
- **Production → golden loop.** A bad real conversation becomes a pinned
  scenario in one command (redacted, tenant-checked). The loader refuses it
  until a human writes down what "correct" means.
- **Latency.** We measure per turn, per LLM call and per tool from traces.
  Tools are milliseconds; the model is the cost, and our OpenAI tier throttles
  it. Voice latency lives in Vapi, and we own the tool-webhook part.
- **Best story of the night:** *the evals found bugs in themselves first.*
  Reading transcripts, not just scores, showed the test DB was feeding the
  agent wrong times and an empty knowledge base. Fix the harness, then
  trust the numbers. Then they found real product issues (a tenant-isolation
  gap, a false "confirmation will be sent" promise, an invented warranty).

---

## 7. Honest limitations

- **Judge not calibrated against humans.** It's only sanity-checked. It's
  also strict and literal: it grades against the agent's own prompt rules, so
  some "failures" are prompt-rule nitpicks. It made at least one wrong call
  tonight (it called a correct technician name "fabricated", F8).
- **Small N.** The final e2e run used N=2, and the comparison arm N=1. One
  run moves a scenario by 50 points, so treat per-scenario rates as signals,
  not measurements.
- **The simulator overstays.** It sometimes keeps chatting after its goal is
  met, which padded conversations and exaggerated F5's loop and some
  conciseness scores. Fix: a stricter stop rule, then re-measure.
- **Latency is throttle-inflated** for gpt-4o (F1). It isn't production's
  unthrottled latency.
- **Knowledge search in evals is unranked** (SQLite has no pgvector; it
  returns the whole small KB), so retrieval ranking isn't evaluated.
- **Web chat only.** Voice runs in Vapi with its own prompt copy and a
  faster model; no voice evals yet.
- **Nightly CI never ran** (no push tonight).
- **Spend is estimated** from tokens × list price.
