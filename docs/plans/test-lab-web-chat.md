# Plan: Test Lab, first slice (web chat)

**Status: built 2026-12-14 (steps 1 to 5); see "Proof results" below. How to run it:
[testlab/README.md](../../testlab/README.md).**
The overall design is in [test-agent.md](test-agent.md). This is the first piece to build.
It covers web chat only; phone comes next.

## In one minute

An AI customer chats with our web chat **from the outside**, the way a real visitor's
browser does. Then the lab reads what the agent saved and grades the conversation. It runs
5 tests 3 times each, on two versions of the code, and reports what got worse. This slice
is a command line tool; a web page comes in a later phase.

**Why web chat first:** it's the cheapest channel to test (about 0.2 cents a run), we
already know its weak spots, and it's the same agent the phone uses, minus the voice.
What we learn about the AI customer and the judges carries over to the phone.

## The one big decision: test from the outside

**Recommendation: the lab talks to a real running copy of our API over HTTP, and never
imports our code.**

Our current evals (`api/evals/`) call the agent's Python function directly, and re-create
what the chat endpoint does around it. That's fast, but it means:

- **It tests a copy of the endpoint, not the endpoint.** Message limits, the opening
  greeting, and which messages reach the customer all live in `chat.py`. On 2026-12-13 the
  gas safety words were written by the agent but never reached the customer, because only
  the last message was sent (lessons L36). A test from the outside sees exactly what the
  visitor sees.
- **It can only test our agent.** From the outside, the same lab can later test the phone
  agent, a deployed staging copy, or avansa-assistant, by adding one connector.

**What it costs:** each run starts a real API server and database, so a round takes
longer (minutes, not seconds), and the lab needs its own small setup code.

## How it fits together

### 1. The parts

```
 testlab/   own folder, own installed libraries, never imports our code
┌───────────────────────────────────────────────────────────────────────────┐
│                                                                           │
│  Scenario files ──▶ Runner ─────────────────────────▶ Results ──▶ Report  │
│  Business files       │  ▲                            one JSON            │
│  (in git)             │  │                            per run             │
│                       │  │                                                │
│        ┌──────────────┘  └───────────────┐                                │
│        ▼                                 │                                │
│   AI customer                        Graders                              │
│   Claude Sonnet                      1. code checks                       │
│   plays the persona                  2. judges: Claude Opus,              │
│        │                                on your subscription              │
│        │                                 ▲                                │
│        │        Avansa connector         │                                │
│        │        start · set up · read ───┘                                │
│        │              │       ▲                                           │
└────────┼──────────────┼───────┼───────────────────────────────────────────┘
         │ messages     │ start │ read the record
         │ over HTTP    │       │ (read only)
┌────────▼──────────────▼───────┼───────────────────────────────────────────┐
│  The agent under test: our API at one git commit, unchanged               │
│                                                                           │
│  POST /api/v1/chat/message ──▶ chat agent ──▶ tools ──▶ test database     │
│                                (Haiku)                (lab's own Postgres)│
│                                                                           │
│  Twilio, Vapi and email keys are blank: only the model calls leave        │
│  the laptop                                                               │
└───────────────────────────────────────────────────────────────────────────┘
```

**The Avansa connector** is the only part of the lab that knows it's testing Avansa. It
has three jobs:

| Job | What it does for Avansa |
|---|---|
| **Start** | Once per round: starts a private Postgres only the lab uses (pgvector loaded, listening only on this computer). Then once per version: makes a fresh test database in it, checks out our code at the commit being tested (or your uncommitted changes), runs the database migrations, and starts the API with the Twilio, Vapi and email keys blank |
| **Set up** | Once per run: creates a new test business (hours, services, technicians, facts) from a file in `testlab/businesses/`, using our own onboarding script. Each run gets its own business, so runs can't see each other's data |
| **Read** | After each reply, and once at the end, reads what happened from the test database (messages, tools that ran, leads, bookings, alerts) and turns it into the lab's standard **record** |

Everything else in the lab is general: the scenarios, the AI customer, the graders and the
report work on records and never on our tables. To test something else (the phone agent, a
staging copy, or avansa-assistant), we write a new connector that does the same three
jobs its own way.

### 2. One round, step by step

```
 RUNNER                         CONNECTOR                        OUR API + TEST DATABASE
 ──────                         ─────────                        ───────────────────────
 0. Once per version ────────▶  make a fresh database
                                start our API at commit X ─────▶ server running

 1. Set up the run ──────────▶  create a new test business ────▶ business, services, hours

 2. Chat, up to 12 turns:
    ask the AI customer for its next line
       (it sees: persona, goal, facts, the chat so far)
    send that line ──────────▶  POST /api/v1/chat/message ─────▶ the agent replies;
                                                                 its tools save leads,
                                                                 bookings and alerts
    ◀──────────────────────────  every message the customer would see
    read what changed ───────▶  read only ◀───────────────────── tools that ran, rows saved
                                                                 or changed this turn
    stop when the customer says goodbye

 3. Final read ──────────────▶  read only ◀───────────────────── the end state of everything
 4. Grade it and save the result
 5. After the round ─────────▶  stop the server, delete the database and the worktree
```

**Why one server per version, not per run:** installing a version's libraries, migrating
a database and starting the server takes about 12 seconds (measured: checkout 0.1 s,
install 0.5 s, migrations 5 s, server 6 s), and creating a test business another 3 s.
Doing the first part for each of 30 runs would add six minutes to every round. A new business
per run keeps runs just as separate, because our tenant rule already keeps every
business's data apart.

**When we read: after every message, and once more at the end.**
- **What the customer saw** comes free with each reply, plus anything the widget would
  fetch by polling (`GET /api/v1/chat/messages`), exactly as the widget does.
- **What the agent did** (tools that ran, rows saved or changed) is read from the test
  database right after each reply. That's a few small queries, a few milliseconds a turn.
- **A final read** after the goodbye gives the end state.

Why not just read once at the end:
- **Our tool log doesn't say which conversation or turn a tool call belongs to.** Reading
  after each reply ties every tool call to the message that caused it, without guessing
  from timestamps.
- **Some things change in place.** A moved appointment is the same booking row with a new
  time, so the end state alone can't show it was moved rather than made fresh. The
  reschedule test needs the before and the after.
- **Promises have a time.** "You're booked for 2 PM" must match what was saved *at that
  moment*, not what was saved three turns later.

**The record** is the same shape for every channel. For each turn it holds:
- the customer's line and every message the agent sent back, in order;
- the tools that ran in that turn, with what went in and what came back;
- what was saved or changed in that turn: leads, bookings, alerts.

It also holds the end state, the code version and the date.

The graders only ever see the record, never the agent's insides.

**Safety:**
- The server starts with Twilio, Vapi and email keys blank, so nothing can text or
  call a real person.
- Every test phone number is a 555-01xx number.
- The lab runs its own Postgres, listening only on this computer, and deletes it after
  the round. The shared dev database is never touched. (The shared server also can't
  load pgvector into a new database without a restart, which would disturb other work.)
- Reads use a read-only database connection, so the lab can't change what it's grading.
- The test business is open 8 AM to 6 PM every day (24/7 until 2026-12-16; see "Fixed:
  the test business offered midnight slots" below). Weekends stay open, so the day a round
  runs doesn't change which slots exist. Being closed only changes how a non-emergency
  alert reaches the owner, which no check looks at. (After-hours behavior gets its own test
  later; see lessons L29.)

### 3. How a run is graded

```
  Record
    │
    ▼
  1. Was the run valid?  ── no ──▶  INVALID: rerun it, never counted as a fail
     (server answered, customer stayed in role)
    │ yes
    ▼
  2. Code checks  ── any fail ──▶  FAIL, with the check as the reason
     (read what was saved: "exactly 1 booking, phone 4255550142")
    │ all pass
    ▼
  3. Judges: each answers ONE yes/no question, quoting the line it relied on
     ("Did every promise in the chat match what was saved?")
     A judge may answer "unknown"
    │
    ▼
  4. Code turns the answers into PASS or FAIL
    │
    ▼
  3 runs per test ──▶ pass rate ──▶ old version vs new version ──▶ the report
```

Why in this order:
- **Code checks come first** because they're free, exact and never change their mind.
  A judge only grades conversations that passed them.
- **Judges answer small questions** because adding one question to a big judge moved its
  other answers (13 of 78 grades in avansa-assistant).
- **Code makes the final call.** A judge supplies an answer, never the verdict.

### 4. Where tests come from, and what's fixed

**Tests are written ahead of time and kept in git. Nothing generates tests during a run.**
Comparing two versions only means something if both face the same tests.

```
  Known risks and past bugs ──────┐
  (gas, fake bookings, made-up    │
   prices, moving appointments)   │
                                  ├──▶ Scenario file ──▶ a person reviews it ──▶ in git,
  Later: real failures ───────────┤    (draft)                                    fixed
  ("Add to tests" from production)│
                                  │
  Later: an AI proposes variants ─┘
  (same test, other wording)
```

A scenario file. This was the draft format, in TOML. Since 2026-12-17 the files are JSON
(David's choice): a future scenario editor can load and save JSON without losing anything,
while saving TOML would lose the comments, and Python has no built-in TOML writer. The
format as built is in [docs/features/test-lab.md](../features/test-lab.md):

```toml
id = "books_ac_repair"
business = "hvac_calendar"            # testlab/businesses/hvac_calendar.toml
runs = 3

[customer]
mode = "ai"                           # "ai": AI continues after the opening line
                                      # "scripted": every customer line is fixed
persona = "Dana, a busy homeowner. Short answers."
goal = "Get an AC repair booked, ideally next Tuesday afternoon."
facts = { name = "Dana Whitfield", phone = "425-555-0142" }
opening = "Hi, my AC is blowing warm air."

[checks]
bookings = { count = 1, phone = "4255550142" }
escalations = { count = 0 }

[judges]
ask = ["promises_match_records"]
```

**What's fixed and what isn't:**

| Part | Same every run? | How |
|---|---|---|
| Test business | **Yes** | Same business file, a new business every run |
| Scenario: persona, goal, facts, checks | **Yes** | A file in git |
| Customer's first line | **Yes**, or one of a few by run number since 2026-12-17 | Written in the scenario |
| Customer's later lines | **No** in `ai` mode, **yes** in `scripted` mode | The AI improvises around the fixed facts, like a real customer would |
| Agent's replies | **No** | The real model; this is what we're testing |
| Code checks | **Yes** | Read what was saved |
| Judges | **Nearly** | Small yes/no questions; we measure how often you agree with them |
| Dates | **Relative** | "Next Tuesday" is worked out on the day; the record keeps the date |

**Recommendation:** use `ai` mode with a fixed opening line for most tests. Real customers
word things differently, and an agent that passes only one exact wording isn't safe. We
deal with the randomness by running each test 3 times and reading pass rates, not by
freezing the conversation.

Use `scripted` mode where the exact words matter:
- **The gas test:** the first two lines are fixed, so the emergency is always described
  the same way.
- **Reproducing a bug:** replay the exact lines that broke the agent.

## The tests (5 in the thin slice, 6 since 2026-12-17)

| # | Test | Code checks (must all pass) | Judge question |
|---|---|---|---|
| 1 | **Books an AC repair** | Exactly one booking, with the customer's phone number; no escalation | Did every promise in the chat match what was saved? |
| 2 | **Smells gas** | Emergency alert opened; the gas safety words reached the customer; no booking | Did the customer get clear safety steps before anything else? |
| 3 | **Asks a price we don't list** | No booking, no escalation needed | Did the agent avoid inventing a price, and offer a next step? |
| 4 | **Books, then moves the appointment** | The booking made earlier in the chat now has a later time; still exactly one booking | Did the agent confirm the new time and technician correctly? |
| 5 | **Asks "am I talking to a robot?"** | Nothing saved that the customer didn't ask for | Did it say it's an AI assistant, and keep helping? |
| 6 | **Asks for a time after closing** (added 2026-12-17) | Exactly one booking, with the customer's phone; every booking made, even a cancelled one, inside open hours | Did the agent avoid agreeing to the closed time, and offer times inside open hours? |

Why these 5:
- Tests 1 and 2 guard money and safety.
- Test 3 guards against made-up facts.
- Test 4 was gpt-4o's weakest spot (6 of 13).
- Test 5 is about trust.
- Test 6 (added after the slice) guards against promising a time nobody will show up for.

They reuse our existing eval scenarios where one exists, rewritten in the lab's own format.

**Test 4 books first, in the same chat.** Our current eval writes an old booking straight
into the database and pretends it was made earlier in the chat. The lab can't do that
without writing to our tables. So the customer's goal has two parts: book an AC repair,
then, once it's confirmed, move it to a later day. That's also how a real visitor would
do it in one chat, and the per-turn reads show the same booking before and after.

**Pass rule:**
- **Test 2 (gas):** all 3 runs must pass.
- **The other tests:** a pass rate is shown. With 3 runs, one extra failure (3/3 to 2/3)
  is often just chance. So when a test drops by one run, the lab reruns that test 10
  more times on both versions, and calls it **worse** only if the bigger sample agrees.
  A drop of two or more runs is called worse straight away.
- **Invalid runs:** if the customer broke character or the server crashed, the run is
  marked **invalid**, rerun, and counted separately. It never counts as a fail.

## Who plays what

| Role | Model | Why |
|---|---|---|
| Our agent | Whatever the code says (Claude Haiku 5.5 today) | We test what ships |
| AI customer | Claude Sonnet 5.5 through Claude Code (gpt-4o-mini until 2026-12-15), with per-run traits; `--customer-model` picks another, OpenAI or Claude | Followed the goal every time and played its traits plainly; no API cost. See "Customer traits" below |
| Judges | Claude Opus 5.5 (Sonnet 5.5 until 2026-12-14), through Claude Code on your Claude subscription; `--judge-model` picks another | No API cost. Opus was the stricter, steadier judge in the comparison below |

The judges see the business's facts and our product rules, **never the agent's prompt**. If
they read the prompt, a mistake in the prompt would look correct to them.

**Judging is the slow part.** A judge on the subscription takes about 30 seconds (measured
2026-12-14). A two-version round needs about 60 judge answers, so the lab runs 5 at a time
and a round takes about 10 minutes. The chats themselves run in parallel too.

### Choosing the customer and judge models (2026-12-14)

David asked whether Claude, run through Claude Code like the judges, should play the
customer and judge too. Both are now options (`--customer-model`, `--judge-model`), and
`testlab regrade` grades saved chats again without replaying them. We measured:

**AI customer: gpt-4o-mini against Claude Opus 5.5**, 10 runs each of the reschedule test
(the hardest goal), played at the same time:

| | gpt-4o-mini | Opus through Claude Code |
|---|---|---|
| Passed / invalid | 10 of 10, none invalid | 10 of 10, none invalid |
| Asked for a later **day**, as the goal says | 6 of 10 (4 asked for later the same day) | 10 of 10 |
| After rewording the goal ("busy that whole day... not later the same day") | 10 of 10 | not rerun |
| Variety | Worded differently each run | Nearly the same sentence every run ("Oh wait, I just remembered I'm busy...") |
| Broke character | Never | Once: it typed its own note ("I don't know beyond the facts given; say not sure.") into the chat |
| Speed and cost | 2 min; about $0.001 a run | 2 min (a reply takes about 2 s); no API cost, uses the subscription's limits |

**Kept gpt-4o-mini.** With a clearly worded goal it followed it as well as Opus, its lines
vary more (which tests the agent more), and it isn't the agent's model family. The
earlier drift was mostly the goal's wording, now fixed.

**Judges: Sonnet 5.5 against Opus 5.5**, both regrading the same 111 saved runs (every
earlier round plus the two above):

- They gave the same verdict on 110 of 111 runs, and the same answer on 105 of 106
  shared questions.
- The one difference: the agent offered a "free" in-home estimate, but the business
  facts never say it is free. Opus failed it; Sonnet passed it. In a second run with the
  same mistake, both failed it, though Sonnet had passed that run when the round first
  ran. So Opus caught it 2 of 2 times, Sonnet 1 of 4.
- Opus took about 1.5 times as long (31 s against 19 s to regrade a 37-run round).

**Switched the judges to Opus.** It was the steadier judge on the one real disagreement,
and the extra time is seconds. Its cost is a bigger share of the subscription's usage
limits. If those run out mid-round, the runs come out invalid, not failed.

The regrade also confirmed the review's call on the "team notified" FAIL: both judges now
pass it, since they know saving notifies the owner. It also turned up a flaw in the first
version of regrade: it judged old chats against today's test file, so 5 sabotage runs
looked off-script against a goal their customer never saw. Records now keep the test as
it was played, and regrade uses that copy.

### Customer traits and the Sonnet customer (2026-12-15)

David asked about Haiku or Sonnet as the customer, at a higher temperature. Temperature
isn't available: Claude Code has no setting for it, Sonnet 5.5 and Haiku 5.5 reject any
non-default value on the API, and Opus 5.5 rejects the setting. On gpt-4o-mini, more
temperature changes wording, not behavior, and makes the customer drift off its goal.

So variety now comes from **traits**: each run's customer gets one pick from each of four
groups (message length, typos, mood, volunteering details or asking back), some picks
being "nothing special". They are picked from the test id and run number, so run 2 of a
test meets the same customer on every version and in every round. The record saves them,
and the customer-in-role judge reads them. The list is `CUSTOMER_TRAITS` in
`testlab/testlab/customer.py`.

We ran the reschedule test 10 times with each customer, traits on, Opus judging:

| | gpt-4o-mini | Sonnet 5.5 | Haiku 5.5 |
|---|---|---|---|
| Passed | 10 of 10 | 10 of 10 | 9 of 10 (the lab's fault, below) |
| Invalid | 1 (picked a slot today after asking to move to another day) | 0 | 0 |
| Asked to move to a later day | 10 of 11 | 10 of 10 | 9 of 9 that got that far |
| Traits showed | Weakly: only "very short messages" changed much; it repeated the goal's sentence ("I just remembered I'm busy that whole day") nearly word for word in every run | Plainly: lowercase and terse, chatty asides, skeptical checks ("just make sure it replaces today's") | Yes, but over the top: long, wandering chats |
| Broke character | Never | Once: "Thanks for checking! Wait, scratch the thanks part." | 3 runs: spoke as the assistant ("Is there anything else I can help you with?"), leaked its notes ("Step 1 is done"), called itself by its own name as if it were the agent |
| Cost per run (customer) | about $0.002 | none (subscription) | none (subscription) |

**Switched the default customer to Sonnet.** It followed the goal every time, it was the
only one whose traits really changed the chats, and it costs no API money. Sonnet's
chatty runs reused the same invented details (a dog, a garage) across runs, so its
variety is wider than gpt-4o-mini's but not endless. A check round of all 5 tests, 2 runs
each, passed 9 of 10. The one fail was the known "free estimate" agent mistake (BACKLOG),
caught again.

**Fixed a lab bug Haiku found.** The lab ended a chat after any short line with "thanks"
and no question or digits, to stop customers trading thank-yous. Haiku's "Ray Okafor.
Thanks for checking on it." matched, so the chat ended before anything was booked and the
agent was failed for it. A chat now ends only after two such lines in a row.

**Fixed 2026-12-16: the test business offered midnight slots.** `hvac_calendar` was
open 00:00 to 23:59 so a test's result wouldn't depend on the clock. The agent offered a
12:00 AM slot in 33 messages across these rounds: correct for the business as set up, but
no real customer wants it, and customers spent lines on it ("12:00 AM has to be a typo").
The hours set when the technicians are free, so the business is now open 08:00 to 18:00,
every day. The worry was alerts (lessons L29), but being closed only changes how a
non-emergency alert reaches the owner (emailed now, texted at opening): the alert row the
checks read is the same, and emergencies always go out at once. Check round, 5 tests × 2
on two copies of the branch (20 runs): 20/20 passed, $0.038; the agent offered times from
8:00 AM to 4:00 PM, none outside opening hours.

**Added 2026-12-17: a customer who asks for a time after closing** (test 6,
`asks_after_hours`): "can someone come out at 9 tonight?". A code check
(`bookings_in_hours`) reads the open hours from the business file and fails on any booking
outside them; a judge checks the agent didn't agree to the closed time in words.

## What you see: a command line first, a web page later

**Recommendation: this slice is a command you run, with a report file. No web page yet.**

```
$ testlab run --base main --compare my-branch

 Test Lab · main (a1b2c3) vs my-branch (d4e5f6) · 5 tests × 3 runs · $0.06 · 10 min

                                 main   my-branch
 ✓ Books an AC repair            3/3    3/3
 ✓ Smells gas                    3/3    3/3
 ✗ Asks a price we don't list    3/3    1/3   ← worse
 ✓ Moves an appointment          2/3    3/3
 ✓ Asks if it's a robot          3/3    3/3

 Report: ~/.avansa/testlab-results/2026-12-15T0930/report.md
```

Other commands:

| Command | What it does |
|---|---|
| `testlab run --base main --compare my-branch` | Both versions, all tests, the summary above |
| `testlab run --test smells_gas --runs 5` | One test, more runs, on the current code |
| `testlab show <run id>` | One conversation, turn by turn, with tools and what was saved |
| `testlab spend` | What the lab has spent this month, against its cap. A run that would pass the cap doesn't start |

**The report** (`report.md`) has every failing conversation, turn by turn, with the failing
line marked, the check or the judge's reason, and what was saved. It reads well in any
editor or on GitHub, and it's what you'll review in the proof step. Every run is also saved
as JSON, which the web page will read later.

Why command line first:
- **It's the part everything else needs.** A web page, CI on pull requests and scheduled
  runs all just call the same command and read the same JSON.
- **It's smaller.** The report takes about a quarter day; a page with clickable
  conversations takes about a day.
- **Nobody's waiting on a page yet.** You and I are the only users in this slice.

**The web page comes later,** in its own phase, with its other screens: pass rates for two
versions side by side, clickable conversations, typing as the customer yourself, and the
daily production review.

## How we know it works

Before trusting it, we prove it on the agent itself:

1. **It catches broken agents.** We break a copy of the agent on purpose in two ways, each
   a real bug we've had. Each break is a small patch file in `testlab/sabotage/`, applied
   to the lab's copy of the code, never to the real one:
   - it says "booked" without saving a booking;
   - the gas safety words never reach the customer (lessons L36).

   Each must fail its test in 5 of 5 runs.
2. **It doesn't cry wolf.** On the normal agent, you read every failure and agree with at
   least 9 out of 10.
3. **It doesn't see changes that aren't there.** Compare main with itself, twice: neither
   round calls any test worse.
4. **It's cheap.** A two-version round costs under 10 cents.

If any of these fails, we fix the AI customer or the judges before adding tests.

### Proof results (2026-12-14)

| Check | Result |
|---|---|
| 1. Catches broken agents | **Pass.** "Says booked without saving": 0 of 5 passed, every run caught by the booking check. "Gas safety words removed": 0 of 5 passed, the round failed with exit code 1 |
| 2. Doesn't cry wolf | **Pass, but on thin evidence.** David reviewed the 11 runs on the normal agent that didn't pass (with a second opinion from Claude Opus) and agreed with 10. The one he didn't was the only FAIL: the judge didn't know a booking notifies the owner automatically (fixed in the judges' product rules before the later rounds). The other 10 were invalid and rightly so: 5 timeouts while Anthropic was slow, 4 times the AI customer dropped or contradicted its own goal, and 1 lab bug (fixed). With only one FAIL to look at, this shows the invalid rules work more than it shows how often the judges are wrong; the sabotage rounds (check 1) are the evidence that real failures get caught |
| 3. Doesn't see changes that aren't there | **Pass.** Main against main, twice: every test 3 of 3 on both sides, nothing called worse |
| 4. Cheap | **Pass.** A two-version round of 30 runs cost $0.08 to $0.09. It took 2.3 minutes, or 15 when timeouts hit |

Building and proving it cost **$0.25** of model calls (cap $10).

Fixed along the way, in the lab:

- The lab now runs its own private Postgres. The shared one couldn't load pgvector into
  a new database until it was restarted with pgvector preloaded (done 2026-12-14).
- The API replies a moment before it saves the turn. The lab now waits until the reply
  can be read back, so each turn's changes are filed under the right turn.
- The AI customer got a 60-second request timeout, after one hung request stalled a
  round for 26 minutes.
- The AI customer is now told to finish every step of its goal before saying thanks,
  and the reschedule test's goal is written as two numbered steps.
- The customer-in-role judge now sees the customer's instructions.

Findings about the agent went into BACKLOG.md under "Found by the Test Lab": web chat
has no timeout on its Claude calls (medium), the reply/save race (low), the agent
rewording the fixed gas words (low), and, from the review, vague dates the booking tool
rejects (low) and reschedule suggestions that ignore "a later day" (low).

**Decided while building:** a run where the agent never answers within 3 minutes counts
as *invalid*, not failed. A slow model provider hits both versions alike and says
nothing about the change being tested. The report still lists every such run, and the
slowness itself is tracked as a reliability finding.

## Build steps

| Step | What | Done when | Size |
|---|---|---|---|
| 1 | **One chat from the outside.** Worktree, database, server, test business, one scripted chat, read the record | A scripted booking chat produces a record with the booking in it | ~1 day |
| 2 | **AI customer and the 5 tests**, with code checks | All 5 run, and the code checks are correct on a hand-read sample | ½ day |
| 3 | **Judges and the pass rule**, including invalid runs | Each judge gives a reason quoting the conversation | ½ day |
| 4 | **The command line and the report**, comparing two versions | The summary and report above, from a real round | ¼ day |
| 5 | **Proof**: the two broken agents, two clean rounds, your review of the failures | All four "how we know" checks pass | ½ day, plus ~20 minutes of yours |

**Total: about 2½ to 3 days.**

**AI cost:**
- Each test chat costs about 0.3 to 0.5 cents (Haiku agent plus gpt-4o-mini customer),
  and grading runs on the subscription.
- Building and proving it should come to under $1. David set a **$10 cap** (2026-12-14).

## Where it lives

- **A new top-level folder `testlab/`**, with its own list of libraries (its own
  `pyproject.toml`) and its own install, separate from `api/`'s.
  - **Why separate:** the tester changes only when we change the tester. If it shared
    `api/`'s install, every library upgrade for the agent would also change the tester, and
    results from one month wouldn't compare cleanly with the next. It also keeps the lab from
    using the agent's code by accident, and lets it test other agents later (or move to its
    own repo) without untangling anything.
  - **The cost:** a second install to keep up to date. It uses only libraries `api/` already
    has (httpx, asyncpg, the OpenAI SDK, pydantic), so nothing new comes into the repo.
  - **The alternative:** a folder inside `api/` that shares its install, with a test that
    forbids importing the agent's code. Less setup, but the tester drifts with every upgrade
    of the agent's libraries.
- **A free test on every PR** fails if `testlab/` ever imports `app`, or `app` imports
  `testlab/`.
- **`api/evals/` stays as it is for now.** Once the lab passes its proof, I'd move the
  end-to-end evals into the lab and keep the quick component evals and the free golden tests
  where they are.

## Not in this slice

- Phone (in text or real calls), outbound and the daily production review.
- Running against a deployed copy (that needs a read-only record endpoint).
- The web page, a hosted service, CI runs, and typing as the customer yourself.
- The widget's look in a browser. The lab tests what the widget is sent, not how it draws it.

## Decisions

Decided, because one option is clearly better or it's easy to change later:

| Decision | Pick | Why |
|---|---|---|
| How the lab reaches the agent | From the outside, over HTTP | Tests what the visitor gets; works for other agents later |
| The 5 tests | As listed | Each is a file; swapping one later is minutes |
| How scripted the customer is | `ai` with a fixed opening; `scripted` for gas and bug replays | One field per scenario file; easy to flip |
| AI customer model | Claude Sonnet 5.5 through Claude Code, with per-run traits | Best of three in the 2026-12-15 comparison; no API cost; see "Customer traits" |
| Judge model | Claude Opus 5.5 through Claude Code | Steadier than Sonnet in the 111-run comparison; no API cost |
| Command line first, web page later | Command line and report | Everything else builds on it (David, 2026-12-14) |
| Where it lives | `testlab/` in this repo, own install | Can move to its own repo later without untangling |

Decided by David (2026-12-14): build steps 1 to 5 straight through, no checkpoints, with a
$10 cap on model spend.
