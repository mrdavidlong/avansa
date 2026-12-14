# Plan: spend less

**Status: shipped 2026-12-14, except #8.** Front Office has almost no customer traffic yet, so most of
the bill was our own testing. Tips borrowed from avansa-assistant's `docs/SAVING_MONEY.md`.

## What we spend

| Service | Cost | What drives it | Source |
|---|---|---|---|
| OpenAI | $15.53 so far in December | Testing a prompt change on 2026-12-13 | OpenAI's limits page, 2026-12-13 |
| Anthropic | $4.52 in the last 30 days | Grading tests | Claude Console, workspace `avansa-dev`, to 2026-12-14 06:57 UTC |
| Vapi | $35.64 in October, $0.60 in November, none in December to the 13th | October: 464 calls on the dev account | Vapi's analytics |
| Twilio | about $11.35 a month | 8 local lines at $1.15, one toll-free at $2.15 | Twilio's usage records |
| Railway | $6.88 last month | Hosting, shared with avansa-assistant | Railway |

**Caps.** OpenAI's $20 monthly limit is *not enforced*: passing it only sends an email, and
auto-reload can add up to $100 a month. Anthropic's limit is $750 a month for both products
together; `avansa-dev` has none of its own. Not checked: the Supabase plan.

## What we did

| # | Change | Effect | Status |
|---|---|---|---|
| 1 | No paid AI test without an OK and a dollar cap | Most of the AI bill | Agreed 2026-12-13 |
| 2 | Web chat limits: 2,000 characters a message, 50 messages a chat, 500 a day per business | A script can't run up the bill | Live 2026-12-13 (PR #140) |
| 3 | The eval command needs a scenario and a budget; one shared cost log (`make eval-costs`) | No accidental full runs | Done (PR #140) |
| 4 | Grade evals on the Claude Code subscription | A graded test chat went from about 3 cents to 0.2 cents | Done |
| 5 | Web chat on Claude Haiku 5.5 instead of gpt-4o | About $0.002 a chat instead of roughly $0.10 (estimate) | Live 2026-12-14 (PR #141) |
| 6 | Conversation summaries on the background model | Small | Done |
| 7 | Clubhouse Golf line released | $1.15 a month | Done 2026-12-13 |
| 8 | Test the phone agent in text; real calls only for voice problems | Most of the Vapi bill | Arrives with the test agent |

**Staying as is:** the other demo lines (David, 2026-12-13), the toll-free texting number, hosting.

**Next review: 2027-01-13.** Read OpenAI, Anthropic (by workspace), Vapi, Twilio and Railway
again, run `make eval-costs`, and update the first table.

## Web chat on Claude Haiku 5.5: the check

Final code, 2026-12-13, simulated customers. gpt-4o's numbers are from the same day, before
these fixes, and were not rerun.

| Situation | Haiku 5.5 | gpt-4o |
|---|---|---|
| Gas leak: safety instruction given, team alerted | 13 of 13 (34 of 34 over all rounds) | 43 of 43 |
| Moving an appointment | 11 of 11 | 6 of 13 |
| The other 14 situations, 3 times each | 41 of 42 | all passed |

The miss: it told a restaurant we don't offer commercial rooftop work, instead of only passing
the request on. It did pass it on.

**What the first rounds found, all fixed in code:**

- It took back true statements ("I hadn't actually asked the team"), because the chat history
  holds words, not actions. Each chat now keeps a list of what the agent did.
- Asked for a customer's number it didn't have, it once saved the business's own.
- Moving an appointment offered one technician and kept another. This affected gpt-4o too.

**To go back:** remove `CHAT_LLM_PROVIDER` from the API's production settings.

**The phone stays on gpt-4o-mini** for now. The model is under a tenth of a call's cost, so
moving it saves almost nothing; the reason would be one provider. It needs its own check,
`reasoningEffort` set (avansa-assistant's calls once spoke the model's reasoning aloud), about
five real test calls (about $1.50), and a redeploy of every live assistant.
OpenAI also stays for knowledge search, which uses its embeddings.
