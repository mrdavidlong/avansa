# Roadmap: strategy and future features

Written 2026-11-17. Status: **proposal**. Nothing here is in V1 scope until
David signs off on it item by item (CLAUDE.md: "no features outside PRD V1
scope without explicit sign-off"). PRD §9 and §18 still define what we build
today. This page covers what might come next, in what order, and why.

Where things live:

- Built vs. planned today: `docs/ARCHITECTURE.md`, "Version status at a glance".
- Scoped engineering work with sizes: `docs/BACKLOG.md`. This page links to
  backlog items by number and doesn't copy their detail.
- How evals work today: `docs/EVALS.md`.

---

## 1. Strategy: where we stand and what to do next

### The situation

- **No paying customers yet.** We have demo tenants and prospect
  conversations, but nobody uses it every day.
- **The product is wide already.** Chat, voice, four booking modes, Google
  Calendar, knowledge base, escalation with team alerts, live transfer,
  takeover, contacts, CSV import/export, and email campaigns (built, off).
- **Some basics that home-service buyers expect aren't wired yet:**
  missed-call text-back, two-way SMS conversations (inbound SMS handles only
  STOP/HELP/START), appointment reminders and review requests (ARCHITECTURE
  "Version status" rows marked ⏳).
- **The market is crowded and split by price.** Third-party roundups (late
  2026; vendor and affiliate sources, so treat as rough): low end around
  $49–199/mo (Rosie, Goodcall, Marlie); middle around $449–789/mo
  (Sameday); high end around $1k–5k/mo, quote-only, built around
  ServiceTitan shops (Avoca). Our hypothesis pricing ($199 / $399 / $799,
  PRD §15) sits in the middle.

### Recommendation: stay on the receptionist, and get 10 businesses using it

**Yes, stick with the AI receptionist for home services until about 10
businesses use it every day and 3–5 pay.** Every other idea on this page
(outreach, ads, CRM) is a bigger product. Each one competes with funded
companies built for only that job, and none of them works without real
businesses giving feedback. Real users also tell us which of those
expansions they'd actually pay for.

But "receptionist only" doesn't mean standing still. Two things make the
receptionist worth picking over the 20 others:

1. **Trust you can see and fix.** Owners are scared the AI will say
   something wrong to a customer. Most receptionists are a black box. Ours
   can show the owner how each conversation went, let them flag a bad one
   and say why, propose the fix, and prove the fix works before it goes
   live (§3). It's the one expansion that makes the core product better
   instead of wider. It's also the deepest AI-engineering story for
   investors: evals, simulation, regression gates.
2. **Proof of money.** "We answered 47 calls" is weak. "We booked $6,200
   of jobs from calls you would have missed" is what keeps a $399 bill
   paid. We have the revenue-recovered tile; tying it to real completed
   jobs (Contacts lead outcomes) and, later, to the ad that brought the
   caller in (§5) is the strongest retention lever we have.

Positioning line to test: *"The AI front office you can trust: it answers
every call, books the job, and shows you exactly how it handled each
customer. Spot something wrong? Tell it once and it's fixed."*

### Should we run Meta/Google ads for Avansa now?

**Run a small, capped test to learn which message works. Don't make ads the
main channel yet.** Reasons:

- With no case study, no reviews and no logo wall, ad clicks land on a page
  with nothing to prove the claim. Conversion will be poor, and we can't
  tell whether the offer or the page is the problem.
- "AI receptionist" keywords are contested by dozens of funded competitors,
  so clicks are expensive.
- An ad click doesn't tell us *why* an owner said no. A phone call or a
  visit does. For the first 10 customers, founder-led selling is faster:
  call and visit Seattle-area shops (PRD §16), supply houses, trade
  associations, and owners from the Porch network.

What the test looks like: about $1–2k over 3–4 weeks, two or three
messages ("never miss a call" vs. "book jobs while you're on a roof" vs.
"see every call it handled"), sending people to a page whose call to
action is "call our AI right now." The live demo number is the best ad we
have. Measure cost per demo call and cost per booked sales meeting. Run it
*after* the first case study if possible.

### The order of work

| Phase | Gate to start | Product | Go-to-market |
|---|---|---|---|
| **Now: get pilots** | today | Close receptionist gaps (missed-call text-back, two-way SMS, reminders). Turn on email (Resend setup). Owner-approval mode. Agent grading in production + "flag a bad conversation" (§3, step 1). Cost measurement (§4). | Founder outbound to 100 local shops; 10 pilots. Small ads message test. |
| **Next: make it sticky** | 3–5 paying | Tuning loop: suggested fixes, sandbox replay, regression check (§3, steps 2–4). AI email in the owner's own inbox (§2). Warm reactivation of the business's own customers (§5). Lead-source tracking. | First case study; referral offer; ads scaled only if cost per meeting works. |
| **Later: widen** | ~20 paying, retention holding | Online A/B of agent versions across businesses. Ad creation and placement (§6). Field-service software integrations (§7). | Second vertical (pick from pilot demand). |
| **Not planned** | | Cold outreach engine, LinkedIn automation (§5). Full CRM (§7). | |

---

## 2. Email: the AI drafts, the owner steers and approves

### What exists (built, off until Resend is set up)

Customers' replies to campaign emails reach the AI at
`reply+<token>@…`; it drafts an answer; while "Approve AI email replies" is
on (default) the owner sends or edits the draft in the Inbox
(ARCHITECTURE "Customer email"; `docs/plans/contacts-and-campaigns.md` M5).
So the draft → edit → approve loop exists for that channel.

### What's proposed

| # | Feature | What it does | Notes |
|---|---|---|---|
| E1 | **Turn on what's built** | Resend domain + webhooks (OPERATIONS §9). | Hours, not days. Do first. |
| E2 | **Steer the draft** | Besides editing the text, the owner types an instruction ("shorter", "offer Thursday instead", "mention the $89 tune-up") and the AI rewrites it. Keep the original, the instruction and the final text. | Small. The instruction + final text pairs are training signal for §3. |
| E3 | **Learn from edits** | When the owner keeps editing the same thing ("always sign off as Mike"), suggest saving it as an instruction or a knowledge fact. | Uses the same suggestion flow as §3 step 2. |
| E4 | **A forwarding address** | `jobs@theirbusiness.com` forwards to the business's Avansa address, so the AI sees new customer email, not just replies to campaigns. | BACKLOG "Email as a channel", option A. Needs filtering (newsletters, receipts, vendors) using the caller-type classifier. |
| E5 | **Connect Gmail / Outlook** | The AI reads the owner's real inbox, drafts replies to customer emails *inside Gmail/Outlook* as drafts, and the owner sends from their own mail app. | Biggest value and biggest cost. Gmail's read/modify scopes are "restricted": Google requires an annual third-party security assessment (CASA) before public use. Microsoft Graph is lighter. Also personal mail in scope, so a strong privacy story is needed. Do after pilots ask for it. |
| E6 | **Auto-send per type** | After trust is earned, the owner lets certain kinds of replies go out without approval (e.g. "answer hours and pricing questions"), others still wait. | Needs the agent grading in §3 to show the approval rate is high first. |

Guardrails for all of them: email bodies are untrusted input (prompt
injection), so booking and sending tools keep the same server-side checks
as chat. Never auto-send to a thread the owner has replied in.

---

## 3. Agent quality: grade the agent, let owners fix it, prove the fix

### Terms: sandbox, simulator, and friends

These are separate ideas that are often used together. The simulator
decides *who is on the other end*; the sandbox decides *whether the agent's
actions have real effects*. A simulation needs a sandbox only when the
agent's tools would touch data or people that matter:

| Term | What it is | Analogy | What we have |
|---|---|---|---|
| **Simulator** | An AI that *plays the customer*. Give it a persona, a goal and facts ("Ray, AC broken, wants Tuesday afternoon") and it talks to our agent like a real caller would. It's *who is on the other end*. | A flight-simulator scenario | ✅ `api/evals/simulator.py`, used by the end-to-end evals |
| **Sandbox** | A safe copy of a business where the agent runs for real, but nothing escapes: texts aren't sent, bookings land on a throwaway calendar, the config under test is a draft, not live. It's *where the test runs*. | A test kitchen | ⚠️ Evals run on a fresh seeded DB (Mike's HVAC). No sandbox for a *real* business's draft config yet. |
| **Simulation** | One run of a simulator against the agent. Inside a sandbox when tools have side effects (the tuning loop below: a real business's draft config). Without one when tools are stubbed, the database is throwaway (our evals seed a fresh Mike's HVAC each run), or real effects are the point (a simulated caller dialing a demo tenant's live number as a smoke or load test). | One flight in the simulator | ✅ for the golden set |
| **Environment** (dev / prod) | A third, separate axis: which copy of the system runs. Any mix works: dev without a sandbox (real Twilio/Resend keys set, so texts really send), dev sandbox (today's evals), prod without a sandbox (smoke test on a demo tenant's live number), prod sandbox (a real business's draft config on prod data with every send and booking blocked). The tuning loop below needs the **prod sandbox**: the business's config and conversations live in prod. Requirements: block sends and bookings in code (`send_sms`, email sender, booking adapters, alerts) keyed on a sandbox flag on the run, not in the prompt; mark simulated conversations and keep them out of the Inbox, revenue recovered, agent grades, alerts and billing; tenant-scoped as usual; a cost cap per business. | Rehearsing on the real stage with the doors locked | ❌ |
| **Replay** | Re-running a *real* past conversation against a new config. A word-for-word replay breaks the moment our agent says something different, so we turn the real transcript into a scenario (persona, goal, facts) and let the simulator improvise from there. | Re-flying a real flight's route | ❌ (the manual version is EVALS §3, "From a real conversation to a golden scenario") |
| **Offline eval** | Grading simulations *before* a change goes live. | Wind tunnel | ✅ the golden set + judge |
| **Online eval** | Grading *real* production conversations after they happen. | Flight data recorder | ❌ BACKLOG #35 |
| **Shadow mode** | A new config answers real conversations in parallel, but its answers are never sent; we grade both. | A co-pilot who doesn't touch the controls | ❌ |
| **A/B test** | Real customers randomly get version A or B; compare outcomes. | Two airlines on one route | ❌ |

### Replace the sentiment badge with an agent grade

**Agree.** Customer sentiment answers "how did the customer feel," which
often isn't about us (someone whose furnace died is upset no matter what).
The owner's real question is "did the AI handle this well?". BACKLOG #35
already designs that reviewer. Proposal:

- One reviewer call per finished conversation (#35) outputs: an **agent
  grade** (good / needs a look / bad), failure categories from a fixed list
  (invented a fact, ignored an instruction, looped, promised a callback
  without recording it, wrong booking action, missed an upsell the
  business asked for), the turns as evidence, and **who fixes it**:
  the business (its instructions, knowledge base, service catalog) or
  Avansa (our prompt or tools).
- Customer mood stays as one field inside that same call (it's free, and
  "booked but the customer ended annoyed" is still worth knowing), but the
  standalone sentiment badge goes away. Fewer LLM calls than today, not
  more (merge, don't add; #36 cost).
- Calibrate against ~20 hand-labeled real conversations before owners see
  any grade (#35 "Trust"). A grade that's confidently wrong costs more
  trust than no grade.

### The tuning loop: flag → suggest → simulate → regression check → publish

This is the end-to-end flow from the request, broken into buildable steps.

**Step 1. Owners flag conversations (thumbs up/down + reason).**
On any conversation: 👍 / 👎, a reason picked from a short list ("wrong
price", "should have offered a discount", "too pushy", "didn't escalate")
plus free text. Stored with the reviewer's grade, so we can measure where
the two disagree (that's the calibration data the reviewer needs). Small.

**Step 2. The system suggests a fix.**
From the flagged conversation + the owner's reason, an LLM proposes a
concrete edit, as a diff the owner can read:
- add a knowledge fact ("jobs over $500 get 10% off"),
- edit the business's custom instructions,
- fix a service in the catalog (price, duration, "we don't do commercial").
If the root cause is *our* prompt or tools, it's not shown as an owner fix;
it goes to the Avansa admin queue (#35 "Who sees what").

BACKLOG warned that a fix suggested from one conversation can be
confidently wrong. Two things make it safe here: the owner gave the reason
(a human label, not the model's guess), and step 3 proves the fix before
anything goes live.

**Step 3. Simulate the flagged conversation with the fix (sandbox).**
Turn the flagged conversation into a scenario (replay, above). Run it 3
times against the *draft* config in a sandbox. Show: before (the real
conversation) vs. after (the simulated ones), and whether the owner's
complaint is gone ("the AI offered 10% off on the $620 job: 3 of 3").

**Step 4. Check it doesn't break anything else.**
Run the draft against the business's **regression set**:
- conversations the owner marked 👍,
- past flagged conversations whose fixes were published (so old fixes stay
  fixed),
- a slice of Avansa's golden set for this booking mode.
Show pass rate before vs. after, and every scenario that got worse. The
owner can publish only if nothing that passed now fails (or they look at
each regression and accept it).

**Step 5. Publish, with versions and undo.**
Every config change becomes a numbered version (instructions, knowledge
facts, catalog, model). Conversations record which version answered them.
One-click roll back. After publish, the online grade (#35) tracks whether
real conversations improved.

**Step 6. Failed production conversations feed the golden set.**
A flagged conversation that's confirmed and fixed becomes a scenario: in
the business's regression set by default, and promoted to Avansa's golden
set (PII scrubbed) when it's a platform failure. This is #35's "Close the
loop."

Prerequisites, in order:
1. Config versioning (a table of agent config versions; conversations
   point at the version that answered).
2. A sandbox for a real business: run the agent against a copy of its
   config with side-effect-free tools (no texts, no real bookings, no
   alerts). The eval harness already has most of this for Mike's HVAC.
3. Transcript → scenario conversion (an LLM call plus owner review).
4. Per-business regression sets, and an eval runner that can run for one
   business on demand. Each run costs money (an end-to-end run is ~$0.20,
   EVALS §2), so cap runs per business per day.

Rough size: steps 1 + reviewer (#35) about a week; steps 2–5 two to three
weeks. Worth splitting into a plan doc before building.

### A/B testing agent versions (for Avansa, not for owners)

Be realistic about volume: a small shop has maybe 20–80 conversations a
week. At that volume, a real-traffic A/B test can't tell two prompts apart
for months. So:

- **Primary comparison is offline:** run versions A and B on the same
  scenarios, same number of runs, and compare pass rate, judge scores,
  cost and latency (LangSmith already compares experiments side by side).
  "Paired" (same scenarios for both) is what makes small numbers useful.
- **Shadow mode** before A/B: B drafts answers on real chats, never sent,
  and the reviewer grades both. No customer risk.
- **Online A/B** only for platform-wide changes (our prompt, the model)
  across many businesses, once there are enough of them. Assign by
  conversation, record the version, compare booking rate, escalation rate,
  agent grade and cost.

What can be tuned: model per surface (lessons L3: voice wants latency,
chat wants tool accuracy), prompt version, knowledge-search settings,
temperature. Not owners' choice for now: owners tune *their* content
(instructions, facts, catalog), Avansa tunes the machinery.

---

## 4. Cost: measure, then cut

BACKLOG #36 has the detailed plan (prompt caching fix, prompt trimming,
fewer model calls, model trials). What this page adds:

| # | Feature | What it does |
|---|---|---|
| C1 | **Cost per conversation, all-in** | Record LLM tokens (#36 "Measure first") *and* Vapi minutes, voice (ElevenLabs), Twilio SMS and phone minutes, embeddings, background calls (reviewer, caller type, summary). Store per conversation and per business. |
| C2 | **Margin per business (admin only)** | Cost vs. plan price per business per month. Tells us whether $199 Starter is viable and which features are expensive. Voice is likely the big one; measure before guessing. |
| C3 | **Cost as an eval dimension** | Every eval experiment reports cost per conversation next to quality, so a model or prompt change is judged on both ("same pass rate, 40% cheaper"). `api/evals/cost.py` estimates this today from list prices. |
| C4 | **Routing by difficulty** (later) | A cheap model for simple turns (hours, pricing), the strong one for booking and escalation. Only if C1 shows it's worth it, and only with the eval gate. |

Do C1 in the "Now" phase: we can't price the product honestly without it.

---

## 5. Outreach: what's allowed, what we'd build

**Not legal advice.** These are the rules as we understand them from
public sources; get a lawyer's review before building any outbound feature,
and re-check, since the FCC has pending rules on AI calls and texts (2024
proposal, not finalized as of this writing).

### The rules that matter (US)

| Channel | Warm (existing customers, they contacted the business) | Cold (people who never contacted the business) |
|---|---|---|
| **Email** | Allowed (CAN-SPAM): identify it as an ad, include a postal address and a working unsubscribe, honor opt-outs. Already built into campaigns. | Legal under CAN-SPAM in the US if those rules are followed, but bought consumer lists wreck deliverability (Gmail/Yahoo bulk-sender rules: spam complaints must stay under 0.3%) and can get the *business's* domain blocked. Canada (CASL) and the EU/UK (GDPR, PECR) require consent. |
| **SMS** | Marketing texts need **prior express written consent** (TCPA). $500–$1,500 per text in damages; class actions are common. Several states (e.g. Florida, Oklahoma, Washington) add stricter rules and quiet hours. Informational texts the customer asked for (reminders, confirmations) are fine. Carrier rules: registered 10DLC campaign, STOP handling (we have both). | **No.** Without consent it's the riskiest channel there is. |
| **Phone calls, AI voice** | The FCC ruled in Feb 2024 (FCC 24-17) that AI-generated voices are "artificial" voices under the TCPA. So *marketing* calls with an AI voice need prior express written consent; an existing business relationship doesn't cover it. Calls the customer asked for (a requested callback, a reminder they agreed to) are a different, safer category. Disclose it's an AI. Check the National Do Not Call list for anything marketing. | **No.** |
| **Phone calls, a human** | Fine, respecting the Do Not Call list and state calling hours. | Legal with DNC scrubbing and state rules; that's a sales team's job, not software. |
| **LinkedIn** | — | LinkedIn's User Agreement forbids bots, scraping and automated activity; accounts get restricted. At most, the AI drafts a message the person sends by hand. |
| **B2B (business to business)** | Same as warm. | Cold email to businesses is common and legal in the US under CAN-SPAM. Relevant only for our businesses that sell to businesses (commercial HVAC, cleaning). |

### What that means for the product

- **Build (Next phase): warm reactivation of the business's own
  customers.** Email campaigns exist. Add: seasonal reminders ("time for
  your fall furnace tune-up"), quote follow-ups and review requests
  (PRD §8.5 follow-up automation, not yet sending), and SMS *only* to
  people with recorded consent (an opt-in checkbox or keyword, stored with
  timestamp and source). AI voice outbound only for calls the customer
  requested (callbacks) or agreed to (reminders). Replies come back to the
  same AI, which is what a generic email tool can't do.
- **Don't build: cold outreach.** It's a separate product (Apollo, Clay,
  Instantly own it), it's mostly illegal on the channels our businesses
  care about (SMS, calls), and one complaint lawsuit could take down a
  small customer and our reputation with it. If B2B businesses ask for it
  later, revisit as cold *email only*, B2B only, with lawyer review.
- **Don't build: LinkedIn automation.** Against LinkedIn's terms.

Consent is a data problem as much as a legal one: a consent ledger (who,
what channel, when, how, the exact wording they agreed to) is the
prerequisite for any outbound SMS or calls. We have the opt-out half
(`SmsOptOut`, email unsubscribes); the opt-in half doesn't exist.

---

## 6. Ads: research, create, place, test, shift budget

### What's realistic

| Step | How | Constraints |
|---|---|---|
| **See what works for similar businesses** | Meta Ad Library (every active ad on Facebook/Instagram is viewable, but its API is limited to political/issue ads and the EU), Google Ads Transparency Center (no official API). Long-running ads are a rough proxy for "this works." | Mostly manual or browser-based research; scraping limits apply. |
| **Create ads** | AI writes copy and generates image/video variations from the business's photos, reviews and services, in the styles that research found. | Image/video generation APIs cost per asset; owners must approve every ad (it speaks for their business). |
| **Place ads** | Meta Marketing API and Google Ads API. | Both need app review / a developer token approval, and business verification. Each business connects its own ad account; we never hold their money. |
| **A/B test, keep winners, make variations** | Run 3–5 variations, compare cost per *booked job*, retire losers, generate new variations of the winner. | Small budgets ($500–2k/mo) give slow, noisy results; mostly let the platforms' own optimization do the per-ad split and focus us on creative and the outcome signal. |
| **Shift budget to winners** | Automated, within caps the owner sets. | Moves real money: owner approval for any increase above their cap (PRD §11 trust stance). |

### Our real advantage: we see what happens after the click

Ad platforms see clicks and calls. We see the call itself, whether it
booked, and (with Contacts lead outcomes) whether the job got done and
for how much. Ads optimized for *completed jobs* instead of clicks is
something an agency or a generic ad tool can't do. So the first ads step
is small and pays off even without an ads product:

- **A1 (Next phase): lead-source tracking.** A tracking number per ad
  channel, and UTM capture on the chat widget, so every lead says where it
  came from. Then the weekly report says "Google ads: 14 calls, 6 booked,
  $3,100 of jobs." Strengthens the ROI story by itself.
- **A2 (Later): send conversions back.** Pass "booked" and "completed"
  events back to Google and Meta (both support offline conversions), so
  their algorithms find more customers like the ones who booked.
- **A3 (Later): creation + testing + budget shifting** as above.

For home services specifically, **Google Local Services Ads** (pay per
lead, "Google Guaranteed" badge) is often the biggest paid channel, and
Google says responsiveness affects ranking there. Answering every LSA call
and message instantly is something the receptionist already does: a sales
angle today, before any ads feature.

---

## 7. CRM: what to take from Salesforce, HubSpot, Dynamics, Zoho, GoHighLevel, Dreamteam

The key fact: **a home-service business's system of record is field-service
software** (ServiceTitan, Housecall Pro, Jobber), not Salesforce or
HubSpot. Those tools hold the jobs, invoices and technicians. Becoming a
second CRM next to them is a fight we'd lose. Being the front office that
*feeds* them is a gap they leave open. So the bar is: take features that
help the front office, integrate for the rest. PRD §18 non-goals (no
pipelines, tags, custom fields, automations) still stand.

| Feature (who does it well) | Do we have it? | Proposal |
|---|---|---|
| Contact list, timeline of every call/chat/email (all of them) | ✅ Contacts | Add SMS and email events to the timeline as those channels go live. |
| Unified inbox incl. two-way SMS (GoHighLevel's core) | ⚠️ No SMS conversations | **Now phase.** Homeowners text; a receptionist that can't answer a text is a gap competitors don't have. |
| Tasks / reminders for the owner ("call José back Thursday") (HubSpot, Salesforce) | ❌ (follow-up queue is for customer messages) | Next phase, small: the AI creates owner tasks from conversations ("customer wants a quote emailed"). |
| AI summaries and next-step suggestions (HubSpot Breeze, Salesforce Agentforce, Dynamics Copilot) | ⚠️ Conversation summaries exist | Next phase: a "what to do next" line per contact. |
| Quote / estimate tracking (Jobber, Housecall Pro) | ⚠️ "Quoted" stage | Keep light: a quote amount and date on the lead, so "quotes waiting 2+ days" and revenue reports use real amounts. |
| Reviews: ask after the job, route unhappy customers to the owner first (GoHighLevel, Podium) | ❌ (PRD §8.5 designed) | Next phase. Review requests after completed jobs are high value and low risk (informational, consent via the booking). |
| Reporting dashboards (all) | ⚠️ Overview tile | Revenue recovered by source (A1), agent grade trends (§3). |
| Pipelines / deal stages (Salesforce, HubSpot) | Non-goal | No. Our derived stages are enough. |
| Workflow builder / automations (GoHighLevel, HubSpot) | Non-goal | No. That's the "agent builder" we said we won't make. |
| Integrations with field-service software | ❌ (Housecall Pro planned, V1.5) | Later phase, but the most-asked integration will decide which first. Push leads and bookings in; pull job outcomes out. |

### CRMs to study when refining Contacts

Contacts (`docs/features/contacts.md`) is built. Before the next round of
changes, look at each of these for the specific thing it does well, not
for its whole feature list:

| CRM | Who it's for | What to study for Contacts |
|---|---|---|
| **Salesforce** (Agentforce) | Enterprise sales and service | How AI agents act on records with permission limits and an audit trail (our trust stance, PRD §11). |
| **HubSpot** (Breeze) | SMB to mid-market marketing + sales | The contact timeline, and the free tier: what a small business gets for $0, which sets expectations. |
| **Microsoft Dynamics 365** (Copilot) | Mid-market and enterprise on Microsoft | Summaries and suggested next steps per record; Outlook integration (relevant to E5). |
| **Zoho CRM** and **Bigin by Zoho** | Small businesses, price-sensitive | Bigin is Zoho's simple pipeline CRM for small teams, the closest to what a small service business would buy on its own. Study how little it asks the owner to set up. Price anchor: vendor and third-party sources put Bigin at about $12–18 per user per month and Zoho CRM at about $14–40, with Zia AI agents bundled in at little or no extra charge (tiers disputed between sources; check zoho.com before quoting). Takeaway: AI features inside a CRM are becoming free, so we charge for answered calls and booked jobs, not for CRM features. Zoho also ships an MCP server, which supports M9. |
| **GoHighLevel** | Marketing agencies serving local businesses | Unified inbox incl. two-way SMS (R2); review requests; missed-call text-back (R1). Also the list of things we said we won't build (PRD §18). |
| **Dreamteam** | Lean B2B sales teams | A CRM that fills itself in from conversations; see below. |
| **Jobber / Housecall Pro / ServiceTitan** | Home-service businesses | Not CRMs in the same sense, but the system our customers actually use. Study their customer and job fields so the contact page holds what a tech needs, and so integration (M3) maps cleanly. |

### Dreamteam (dreamteam.ai): the AI-native CRM benchmark

What it is (from its home page, 2026-11-18): an "AI-native CRM" for lean
**B2B sales teams**. Its pitch is "Legacy CRMs wait for someone to type":
it builds each deal's record from email, calendar, meeting recordings and
notes, and four named AI teammates do the work: Rachel (research briefs on
contacts and companies), Sally (meeting prep, deal status, follow-up
drafts), Raj (pipeline monitoring, flags at-risk deals) and Alex (sets up
pipelines and routing rules from plain-English requests). Also: fields
filled in automatically from conversations, "ask your CRM" questions,
data-quality flags (missing fields, duplicates), and access from Claude or
ChatGPT via MCP plus a public API. SOC 2 Type II. No public pricing
("Schedule a demo"). Announced a $53M raise (Accel, Together Fund, Premji
Invest).

It isn't a competitor: it sells to B2B sales teams working deals, and we
sell to service businesses answering homeowners. But its *idea* is the one
to copy: **the CRM fills itself in from conversations, and the AI does the
follow-through.** We already start there (the AI writes the lead, the
contact and the caller type from every call), which is exactly what a
plumber with no time for data entry needs. What to take:

| Dreamteam idea | Avansa version | Priority |
|---|---|---|
| Fields fill themselves from conversations | Already the core: leads, contacts, caller type. Extend: address, equipment ("12-year-old Carrier furnace"), job notes, quote amount (M2), all with the edit history Contacts already keeps. | P1 (M4) |
| "Ask your CRM" | Ask in plain English: "which quotes from last month never booked?", "who hasn't had a tune-up in a year?". Read-only, business-scoped queries. Pairs with campaigns: the answer becomes a recipient list. | P1 (M5) |
| Raj: pipeline monitoring, flags risk | A weekly "needs your attention" digest: quotes going cold, unhappy customers who booked anyway, unanswered emails, conversations the agent graded poorly (§3). Fits the existing weekly report. | P1 (M6) |
| Rachel: research briefs | Before a booked job: a short brief for the tech ("returning customer, last visit fixed the capacitor, asked about financing"). Built from our own history, not web research about homeowners (privacy). | P2 (M7) |
| Alex: configure in plain English | Owners change settings by asking ("we're closed the day after Thanksgiving", "stop offering Saturday slots"), shown as a diff to approve. Same machinery as the tuning loop's suggested fix (§3 step 2). Not a workflow builder: it only edits settings that already exist. | P2 (M8) |
| MCP + API access from Claude/ChatGPT | An Avansa MCP server: owners ask Claude or ChatGPT about their leads and bookings. Read-only first, tenant-scoped by the owner's login. Cheap to build, and fits the "agent platform" long term (CLAUDE.md principle 5). | P2 (M9) |
| Data-quality flags | Contacts already merges duplicates on import. Add: "3 contacts look like the same person" and "missing address" prompts. | P2 (in M4) |
| Named AI teammates | Matches PRD §2's "AI Employees" vision. Today it's one receptionist; naming the jobs (answering, follow-up, reviews) as teammates is a positioning choice worth testing in sales conversations, not a build item. | — |

---

## 8. Full feature list

Priority: **P0** = Now phase (to get pilots), **P1** = Next (once 3–5
pay), **P2** = Later, **—** = not planned. Sizes are rough.

| # | Feature | Area | Priority | Size | Where it's detailed |
|---|---|---|---|---|---|
| R1 | Missed-call text-back | Receptionist | P0 | ~3 days | PRD §8.2, BACKLOG "Missed-call text-back" |
| R2 | Two-way SMS conversations | Receptionist | P0 | ~1 week | §7 |
| R3 | Appointment reminders | Receptionist | P0 | ~2 days | BACKLOG #28 |
| R4 | Owner-approval mode (first 14 days) | Trust | P0 | ~3 days | PRD §11; not built yet (only per-booking and follow-up approval exist) |
| E1 | Turn on customer email (Resend) | Email | P0 | hours | OPERATIONS §9 |
| Q1 | Agent grade per conversation (replaces sentiment badge) | Quality | P0 | ~3–5 days | §3, BACKLOG #35 |
| Q2 | Owner 👍/👎 + reason on conversations | Quality | P0 | ~1–2 days | §3 step 1 |
| C1 | All-in cost per conversation | Cost | P0 | ~1–2 days | §4, BACKLOG #36 |
| C1b | Prompt-cache fix | Cost | P0 | ~0.5 day | BACKLOG #36 |
| Q3 | Config versioning + rollback | Quality | P1 | ~3 days | §3 step 5 |
| Q4 | Suggested fix from a flagged conversation | Quality | P1 | ~3 days | §3 step 2 |
| Q5 | Business sandbox + replay a conversation | Quality | P1 | ~1 week | §3 step 3 |
| Q6 | Per-business regression set + check | Quality | P1 | ~1 week | §3 step 4 |
| Q7 | Production failures → golden set | Quality | P1 | ~2 days | §3 step 6 |
| C2 | Margin per business (admin) | Cost | P1 | ~2 days | §4 |
| C3 | Cost in every eval experiment | Cost | P1 | ~1 day | §4 |
| E2 | Steer an email draft with an instruction | Email | P1 | ~2 days | §2 |
| E3 | Learn from repeated edits | Email | P1 | ~2 days | §2 |
| E4 | Forwarding address for new customer email | Email | P1 | ~3 days | §2 |
| O1 | Consent ledger (opt-in) | Outreach | P1 | ~3 days | §5 |
| O2 | Seasonal reminders, quote follow-ups, review requests | Outreach | P1 | ~1 week | §5, PRD §8.5 |
| A1 | Lead-source tracking (numbers + UTM) | Ads | P1 | ~3 days | §6 |
| M1 | Owner tasks from conversations | CRM | P1 | ~2 days | §7 |
| M2 | Quote amount/date on leads | CRM | P1 | ~1 day | §7 |
| M4 | More fields filled from conversations (address, equipment, job notes) + data-quality prompts | CRM | P1 | ~3 days | §7 Dreamteam |
| M5 | Ask your contacts in plain English (read-only) | CRM | P1 | ~1 week | §7 Dreamteam |
| M6 | Weekly "needs your attention" digest | CRM | P1 | ~3 days | §7 Dreamteam |
| E5 | Connect Gmail/Outlook, draft in the owner's inbox | Email | P2 | ~2–3 weeks + Google security assessment | §2 |
| E6 | Auto-send by email type | Email | P2 | ~3 days | §2 |
| Q8 | Shadow mode for new agent versions | Quality | P2 | ~1 week | §3 |
| Q9 | Online A/B of platform versions | Quality | P2 | ~1 week | §3 |
| C4 | Model routing by difficulty | Cost | P2 | ~1 week | §4 |
| A2 | Send booked/completed conversions to Google/Meta | Ads | P2 | ~1 week | §6 |
| A3 | Ad research, creation, placement, testing, budget shifting | Ads | P2 | months | §6 |
| M3 | Field-service software integration (first one) | CRM | P2 | ~2 weeks each | §7 |
| M7 | Pre-job brief for the tech | CRM | P2 | ~2 days | §7 Dreamteam |
| M8 | Change settings in plain English (diff to approve) | CRM | P2 | ~1 week | §7 Dreamteam, §3 step 2 |
| M9 | Avansa MCP server (read-only, tenant-scoped) | Platform | P2 | ~1 week | §7 Dreamteam |
| O3 | Outbound AI calls the customer requested (callbacks) | Outreach | P2 | ~1 week | §5 |
| X1 | Cold outreach (SMS, calls, consumer email) | Outreach | — | | §5: legal risk, other product |
| X2 | LinkedIn automation | Outreach | — | | §5: against LinkedIn terms |
| X3 | Pipelines, workflow builder, full CRM | CRM | — | | PRD §18 |

---

## 9. Open questions for David

1. **Owner-facing grade, or admin-only first?** Recommendation: admin-only
   until calibrated on ~20 real conversations, then owners.
2. **Which field-service tool do pilots use?** Decides M3 and whether
   Housecall Pro stays the first integration.
3. **Ads test budget and timing.** Recommendation: $1–2k after the first
   case study.
