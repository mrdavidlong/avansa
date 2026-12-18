# Test Lab

An AI test agent for Avansa's web chat. It plays customers against a real copy of the
agent, then checks what the agent **said** against what it **saved**. Its main job is
answering one question before a merge: *is this branch worse than main?*

How it works, with diagrams: [docs/features/test-lab.md](../docs/features/test-lab.md).
Why it was built this way, and the measurements behind each choice:
[docs/plans/test-lab-web-chat.md](../docs/plans/test-lab-web-chat.md).

## Words used here

- **Test**: one customer situation, written as a file in `scenarios/` (for example
  `smells_gas`: a customer reports a gas smell). It says who the customer is, what they
  want, and what counts as handling it right.
- **Run**: one full chat between the AI customer and the agent for one test, then its
  grading. Each run starts with a new test business, so no run sees another's data.
  `--runs 5` plays each test five times, because the agent doesn't answer the same way
  every time and one chat proves little.
- **Version**: the code being tested, such as `main` or your branch.
- **Round**: one `testlab run` command: every chosen test, run the chosen number of
  times on each version, plus the report at the end.
- **Traits**: 0 to 4 writing habits added to the AI customer for one run, on top of the
  test's persona, such as short messages, typos or a hurried mood. Run 2 of a test always
  gets the same traits, so both versions meet the same customer. How they're picked:
  [Customer traits](#customer-traits).

## Run it

```bash
cd testlab
uv sync --extra dev

uv run testlab run --base main --compare <your-branch> # is your branch worse than main?
uv run testlab run                                  # every test on the code as it is now
uv run testlab run --test smells_gas --runs 5       # one test, five times
uv run testlab show ~/.avansa/testlab-results/<round>/runs/<version>/<run>.json   # read one conversation
uv run testlab regrade ~/.avansa/testlab-results/<round> --judge-model claude-opus-5-5  # same chats, new judges
uv run testlab spend                                # this month's spend and the cap
```

A round prints a table and writes `~/.avansa/testlab-results/<time>/` (outside the repo, so it outlives
the worktree you ran from; `TESTLAB_RESULTS_DIR` picks another folder): `report.md` (every failed run with
the reason and the conversation), `summary.json`, and one JSON record per run. The
command exits with 1 when a test got worse or a safety test failed, and with 2 when the
round can't start (an unknown branch name, or a server that won't start).

You need:

- Postgres 18 with pgvector installed (Homebrew: `postgresql@18` and `pgvector`). The lab
  itself stores nothing there: it runs a real copy of the Avansa API, which needs Postgres,
  and its first migration turns on pgvector (for knowledge-base search), so migrations fail
  without it. The lab also reads that database to check what the agent saved. It starts
  its **own** private Postgres for each round, so the shared dev database is never
  touched. `TESTLAB_PG_BIN` points it at another Postgres.
- `OPENAI_API_KEY` and `ANTHROPIC_API_KEY`, from your environment or the main checkout's
  `api/.env`. Nothing else is read from it.
- The `claude` command signed in to a Claude subscription. The judges run there, so
  grading costs nothing per call.

## Who plays the customer and who judges

| Role | Default | Option | Runs on |
|---|---|---|---|
| AI customer | claude-sonnet-5-5, with new traits each run ([Customer traits](#customer-traits)) | `--customer-model` | Any Claude model name (`claude-...`) runs through Claude Code on your Claude subscription, with no API cost: the lab runs `claude -p`, which sends one prompt, prints the answer and exits. An OpenAI model name (e.g. gpt-4o-mini) uses the OpenAI API |
| Judges | claude-opus-5-5 | `--judge-model` | Always Claude Code on the subscription |

Calls through Claude Code count towards the subscription's usage limits. When the limit
runs out, those calls fail and the runs come out invalid, not failed. Each round's
`summary.json` records both models, since answers from different models aren't directly
comparable. Why these defaults (measured 2026-12-14): see "Choosing the customer and
judge models" and "Customer traits" in the plan.

`testlab regrade ~/.avansa/testlab-results/<round>` grades a finished round's saved chats again, without
replaying them, and lists what changed. Use it to try a different judge model or a
changed judge question on the same chats. Each record keeps the test as it was played,
so the chats are judged against the goal the customer really had.

### Customer traits

Traits make each run's customer write a little differently, so the agent isn't tested
against one tidy customer. `CUSTOMER_TRAITS` in `testlab/customer.py` holds four groups:

| Group | Entries (each equally likely) | Chance of a trait |
|---|---|---|
| Message length | `None`, very short messages, chatty | 2 in 3 |
| Typos | `None`, `None`, skips capitals and makes the odd typo | 1 in 3 |
| Mood | `None`, in a hurry, a little skeptical, friendly and relaxed | 3 in 4 |
| Details | `None`, mentions details before asked, answers a question with a question | 2 in 3 |

Every run makes exactly four picks, one from each group. `None` means "normal in this
way" and is dropped, so the customer ends up with 0 to 4 traits and has all of them at
once. Run 2 of `books_ac_repair`, for example, picked very short messages, `None`,
skeptical and answers with a question: a terse, skeptical customer with no typos.

- **Why `None`:** without it every customer would carry four habits at once, and every
  customer would make typos (the only other entry in that group). Most real customers
  write normally.
- **The odds:** the number of `None`s in a group sets how often its traits appear. Add a
  `None` to make them rarer, remove one to make them more common. Where `None` sits
  doesn't matter.
- **Same customer every time:** the picks are seeded with the test and run number, so run
  2 of a test meets the same customer on every version and in every round. Reordering a
  group keeps the odds but changes which run gets which trait, so don't compare rounds
  from before and after a reorder.
- **Traits aren't mistaken for the customer going off script:** when a run fails, one
  more AI judge checks whether the AI customer caused it, by wandering from its goal or
  making up facts. If so, the run is thrown out and played again instead of counting
  against the agent. That judge is shown the run's traits, so a customer told to type
  very short messages or answer questions with questions isn't wrongly blamed for doing
  just that.
- Each run's record saves its traits as `customer_traits`.

Why traits and not temperature: Claude models take no temperature setting, and on
gpt-4o-mini a higher one changes wording, not behavior.

## What it costs

About a quarter of a cent per run: only the agent (on Haiku) costs money, since the
customer and judges run on the subscription. A round of the five tests (before the sixth was added),
2 runs each, measured $0.016 (2026-12-15); with gpt-4o-mini as the customer, a two-version round of 30
runs measured $0.08 to $0.09 and took 2½ minutes (15 when Anthropic was slow). Spending goes into
the shared `~/.avansa/eval-costs.jsonl`. A round that would take the month past
`TESTLAB_MONTHLY_CAP_USD` (default $10) won't start.

## How a round works

1. Each version is checked out into a temporary git worktree. It gets its own
   database and its own API server with the texting, calling and email keys removed.
2. Every run creates a new test business from `businesses/`, so runs never see each
   other's data.
3. The AI customer chats through the same endpoints as the website widget. After every
   reply the lab reads, over a read-only connection, which tools ran and what was saved.
4. Grading, in order:
   - A server error makes the run invalid.
   - Code checks.
   - One AI judge per yes/no question, each quoting the line it relied on.
   - Code makes the final call. A failed run gets one more question: did the customer
     stay in role? If not, the run is invalid and replaced.
5. Pass rule:
   - A test that drops by two or more runs is **worse**.
   - A drop of one run triggers 10 more runs on both versions before deciding.
   - The gas test must pass every run.

## Add a test

Copy a file in `scenarios/` and change it. The format is checked strictly: a misspelled
key or an unknown judge question stops the round with an error, never silently skips.

- `[customer]`: who the AI customer plays, its goal, its facts, and its fixed opening
  lines. With `mode = "scripted"` it sends only those lines.
- `[checks]`: exact, free checks on what was saved and shown, listed in
  `testlab/scenario.py`.
- `judges`: questions from `QUESTIONS` in `testlab/judges.py`. Add a new question there:
  one yes/no question per judge.

## Prove it still catches bugs

`sabotage/` holds patches that break the agent on purpose. The lab applies one to its
temporary checkout only, never to your code:

```bash
uv run testlab run --test books_ac_repair --runs 5 --sabotage fake_booking     # must fail 5/5
uv run testlab run --test smells_gas --runs 5 --sabotage no_safety_words       # must fail 5/5
```

## Rules it keeps

- **It never imports the API's code.** It talks over HTTP and reads the database, so it
  can't share a bug with the agent (`tests/test_parts.py` checks this).
- **No real person is reached.** The server runs without Twilio, Vapi, Resend or Google
  keys, and the lab refuses a checkout that has an `api/.env`.
- **Judges never see the agent's prompt.** They read the business's facts, the product
  rules, and the conversation with its tool calls and saved rows.
