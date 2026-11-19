# Plan: Escalation — getting a human on an urgent customer issue

**Status: Phase 1 shipped 2026-11-08** (emergencies, repeat callers, email
fallback; see ARCHITECTURE "Conversation escalation"). **Phase 2.1 shipped
2026-11-08** (the alert list, staff consent + contact card, Settings → Team &
alerts with editable emergencies). **Phase 2.2 shipped 2026-11-08** (claim
links and page, "X is handling it", one re-alert after 10 minutes, after-hours
texts held until opening). **Phase 2b shipped 2026-11-08** (web chat takeover
from the claim page and the Inbox). **Phase 3 shipped 2026-11-08, off by
default**: live transfer runs on our own Twilio call script instead of Vapi's
transfer (no ring timeout on Twilio, drops unanswered calls), with call
screening ("press 1") in place of voicemail detection. It has not been tried
on a real call yet; do that with David's phone before any business turns it
on. Designed with David over 2026-11-07/08.
The decisions below are Claude's recommendations, and David can override any
of them. Phase 3 (live transfer) also needs a PRD scope sign-off before it's
built. Live transfer is listed in ARCHITECTURE.md as V1.5, so the sign-off
is to pull it forward. It also answers the 2026-10-01 feature request
"Transfer the call to a person when the caller asks for one" (BACKLOG,
Feature requests). This plan supersedes the recipient part of
`docs/plans/34-owner-alert-email-fallback.md` (#34's email *sender* and
*fallback trigger* still stand) and folds in backlog #26.

## Why

The AI already escalates (`handoff_to_human`), and the owner gets one SMS at
`settings_json.notification_phone`. Four gaps remain, all trust problems in
the PRD §11 sense: a customer is waiting and nobody may know.

1. **A failed text goes nowhere.** Twilio reports the failure (#32), but no
   second channel exists. Seen live: error 30044.
2. **Emergencies aren't escalations.** A gas smell is saved as a lead with
   `urgency="emergency"` and sends a "New lead (URGENT)" text, the same alert
   type as a tune-up request.
3. **Only one person is alerted.** Real crews have an owner, a dispatcher and
   techs.
4. **A caller with an emergency can't reach a human.** The AI can only take
   a message.

## How this fits the product plan (PRD)

- **It's the PRD's own trust promise.** PRD §11 asks for confidence-based
  escalation, a full audit trail and one-click human takeover. This plan
  delivers the alerting and phone side of that.
- **Owner email isn't the "email channel."** PRD §9 rules out email as a
  *customer* channel. Owner alerts by email are owner notifications, like
  the weekly recovered-revenue email PRD §9 already includes.
- **Human takeover is a PRD P0** (§10 "Human takeover with one click" and
  "Owner quick-reply"; §11). ARCHITECTURE lists it as V1.5, not built. Web
  chat takeover is the chat half of escalation, so it's scheduled here as
  Phase 2b rather than left in the backlog.
- **One job runner for escalation and follow-ups.** Phase 2's timed work
  (re-alerts, holding texts until opening) has the same shape as PRD §8.5's
  follow-ups (missed-call recovery, quote follow-ups, reminders, review
  requests): a row with a `due_at` that a worker fires. Build one runner,
  not two. ARCHITECTURE names Inngest/Trigger.dev as "chosen but not wired."
  Which runner to use is an open decision (see Open decisions).
- **Vertical-flexible.** Emergency symptoms and safety wording are config
  per vertical (e.g. dental: "severe swelling or trouble breathing → 911"),
  never `if vertical == ...` code.
- **Tiers (PRD §15).** Alerts, claiming and email work in every tier. Live
  transfer is phone-only, so it belongs to Standard and up, which is where
  AI phone answering lives.
- **Settings home.** Settings → Notifications becomes "Team & alerts": the
  list of people, their channels, transfer hours and emergency symptoms.

## The user experience

### Two kinds of escalation

| | Call me back | Emergency |
|---|---|---|
| Example | Billing complaint, "let me talk to a person" | Gas smell, burst pipe, no heat at 10°F |
| How it's detected | Unchanged: upset, out of scope, asks for a person or callback | **Symptoms**, from an editable per-business list with per-vertical defaults. Callers rarely say "emergency." |
| What the AI says | "I've passed this to the team; someone will call you back as soon as possible." | Safety instructions first where they apply (gas or CO: "leave the house and call the gas company or 911 from outside"). Then transfer or alert. |
| Time promise | **None.** Only promise what is always true. | **None.** |

Before treating a call as an emergency, the AI asks one confirming question
("Is there a gas smell in the house right now?"). A false 2am wake-up is how
owners learn to switch the feature off.

### One ordered list of people per business

| # | Person | Alerts by | Takes live emergency calls |
|---|---|---|---|
| 1 | Mike (owner) | SMS + email | ✅ |
| 2 | Sara (dispatcher) | SMS | ❌ |
| 3 | Tom (tech) | SMS | ✅ |

- **Alerts** (no customer on the line) go to **everyone at once**, each by
  the channels that person chose.
- **Live transfer** (customer on a phone call) rings only the ✅ people,
  **one at a time in list order**, at most 3, about 15s each (shorter than
  carrier call forwarding, see "No transfer loops").

### Claiming: avoiding stepping on each other

Every alert carries a **claim link**:

> Mike's HVAC: Jane Doe needs a callback (billing). Take it: business.avansa.ai/c/…

The link opens a page with the customer, the problem, a "Call Jane" button
and "I'll take it." The first person to tap either owns the escalation:
calling claims it on the way to the dialer (2026-11-19), and "I'll take it"
is for handling it another way (a text, web chat, another phone).
Everyone else gets "Tom is handling Jane Doe," and the Inbox shows "Claimed
by Tom." The existing Handled toggle closes it.

### Live transfer flow (phone calls, when turned on)

Two triggers, both only during the hours transfer is on:
- **An emergency**, after the confirming question.
- **The caller asks for a person.** This is the 2026-10-01 request. Upset
  callers usually ask for a person, so this covers them too.

1. The AI confirms the emergency and gives safety instructions where they
   apply, or acknowledges the request for a person.
2. "I'm connecting you to the on-call tech now. This can take a minute or
   two."
3. The AI rings tech 1. At the same moment, tech 1 gets a heads-up text
   ("Incoming Avansa transfer: Jane Doe, 12 Elm St, no heat"). If the
   transfer spike shows Vapi's warm transfer is reliable, the AI also briefs
   the tech by voice before connecting. If not, ship a cold transfer: the
   text already does the briefing, and cold transfers are simpler and more
   reliable.
4. If there's no answer or it reaches voicemail, the AI tries the next ✅
   person, telling the customer it's still trying.
5. If nobody answers, or the customer hangs up mid-transfer, the AI takes the
   details and an **urgent alert** goes to the whole list.

The setting for when transfer is on: **off** (default), **after hours only**,
or **24/7**. When transfer is off for the current time, an emergency gets
safety instructions and an urgent alert to everyone, the same as web chat.

## Decisions (recommendation and reason)

| # | Decision | Chosen | Why | Cost |
|---|---|---|---|---|
| D1 | Claim by link or by SMS reply ("Reply 1 A7") | **Link** | One mechanism for SMS and email. Each link belongs to one alert, so there's no ambiguity when two are open. Email replies are unreliable acknowledgements (PagerDuty hit the same problem). PRD §11's planned V1.1 "SMS-reply-to-cancel" booking undo should use a "Tap to undo" link for the same reasons, so owners learn one pattern. | One extra tap compared with texting "1." |
| D2 | After-hours non-emergencies | **Email now, hold the text until opening** (emergencies always text) | Texting the whole crew at 10pm for a billing question trains people to mute alerts, and then the 2am emergency is missed too. Email still records it at once. | A complaint waits for opening time. That's acceptable because the customer was never promised a time. |
| D3 | Live transfer in scope? | **Yes, as Phase 3: opt-in, in order, up to 3 people** | The main thing a home-services owner would pay an answering service for. Competitors are judged on it. Opt-in plus the confirming question keeps false wake-ups rare. | The most complex phase, and it depends on real-call testing (see Risks). |
| D4 | Callback time promise | **None by default** | The AI must never promise what the business can't keep (PRD §11). A business opt-in "we call back within __ min" can come later if pilots ask. | Less reassuring wording. |
| D5 | Email: separate sender | **A separate Resend team, "Avansa Front Office," sending from `business.avansa.ai`** | Alert emails carry our customers' customers' names and numbers, so they stay out of the assistant product's Resend team and logs. Owners recognize the sender because it matches the dashboard address. DNS works the same way as `my.avansa.ai`: records go under `send.` and `resend._domainkey.`, not on the Vercel CNAME. | One more Resend team to manage. |
| D6 | Claimed-but-not-handled reminder | **Not in V1** | Needs the scheduler, and adds noise. The Inbox already shows "Claimed by Tom, not handled." Add it later if claimed items get forgotten. | — |

#34's sender changes from `notify.avansa.ai` to `business.avansa.ai`. #34's
D4 (email the owner's login addresses) **stays for Phase 1**, because the
list doesn't exist until Phase 2. Phase 2 then replaces it with the list.

## Requirements found in review

- **Staff consent (A2P 10DLC).** A newly added person gets "Reply YES to get
  Avansa alerts for Mike's HVAC" and receives no texts until they do. The
  owner's existing `notification_phone` moves over as already consented,
  because they typed it in themselves.
- **Contact card.** The consent text includes a vCard ("Avansa – Mike's HVAC
  Emergency"). A transfer shows our Twilio number, and an unknown number at
  2am usually goes unanswered.
- **Duplicate calls.** A new escalation from a customer who already has an
  **open** (not handled) escalation attaches to it, however long ago it was
  opened. The team gets "Jane called again," not a second round of alerts.
  Once handled, a new call opens a fresh escalation (today's reopen
  behaviour). Customers are matched by phone number, or by customer record
  in web chat.
- **One alert per emergency.** Today an emergency sends a "New lead
  (URGENT)" text. Once it becomes an escalation, it sends the escalation
  alert *instead*, never both.
- **Fixed safety wording.** Safety instructions are exact text stored with
  the vertical defaults, which the owner can review. The model reads them
  out; it never makes them up. Advice the LLM improvises in a gas emergency
  is a liability.
- **No transfer loops.** Many businesses forward their main line to Avansa
  when nobody answers. If that main line were on the ✅ list, a transfer
  would ring it, go unanswered, forward back to Avansa, and the AI would
  answer its own transfer. Transfer numbers must be personal cells: reject
  the business's own forwarding numbers and Avansa numbers in Settings.
  That isn't enough on its own: for many owner-operators, **their personal
  cell is the business line** (PRD §8.8 conditional forwarding after 4–5
  rings), and Settings can't detect forwarding. So each transfer ring stops
  at **about 15 seconds, before a carrier's ~20–25s forward kicks in**. The
  transfer spike must confirm this against a real forwarded cell.
- **Claim link security.** A long random token (not a short code). It expires
  when the escalation is handled or after 7 days, matching transcript
  retention. Claiming is atomic (`UPDATE … WHERE claimed_by IS NULL`): if two
  people tap at once, one wins and the other sees "Tom already has it."
- **Audit trail.** Every ring attempt, alert, delivery status, claim and
  handled event goes on the conversation, extending the existing "Owner
  Alerts" trace. Example: "rang Mike at 2:14am, no answer; rang Tom, connected
  after 18s." Time-to-claim and transfer answer rate fall out of the same data.
- **Web chat.** There's no call to transfer, so: safety instructions, an
  urgent alert to everyone, and "the team has been notified." The chat
  equivalent of a transfer is the separate "Human takeover" feature request
  (BACKLOG). Once it exists, the claim page can offer "Reply in chat."
- **Tenant isolation.** The list, claim tokens and the claim page are all
  scoped by `business_id`. A token resolves to exactly one business's
  escalation.

## How we'll know it works

Measured from the audit trail, per business and overall:

- **Time to claim:** median minutes from alert to claim. Target under 15
  minutes in business hours.
- **Unclaimed escalations:** count still open after 1 hour. Target zero.
- **Transfer answer rate:** share of live transfers a human picks up.
- **False emergencies:** share of emergencies the claimer marks "not
  urgent." This shows whether the symptom lists need tuning.

## Phases

| Phase | Scope | Depends on |
|---|---|---|
| **1** | Emergency symptoms become escalations (per-vertical defaults in the service catalog or intake config, not code branches), with safety instructions and the confirming question. Duplicate-call merging. Email sender plus fallback when the SMS fails (#34's implementation, sender changed to `business.avansa.ai`). | Prompt change, so evals plus a Vapi redeploy to every live assistant. Resend team, domain and key (setup below). |
| **2** | The ordered list (#26) with per-person channels, staff consent and the vCard. Claim link and page. Re-alert to everyone if unclaimed after about 10 minutes. After-hours text holding (D2). For a held alert, the 10-minute clock starts when the texts actually go out at opening, not when the call came in. | **A scheduler**, which doesn't exist yet. The same one unblocks #28 (appointment reminders). Business hours and timezone already exist on `Business`. |
| **2b** | Web chat takeover (PRD P0): the claim page's "Reply in chat," an Inbox "Take over / Hand back to AI," a reply box that works on a phone, and the widget checking for new messages every ~3s. The design is in BACKLOG → "Human takeover." | Phase 2's claim page. No scheduler (the "nobody joined in ~3 min" check runs on the widget's own requests). |
| **3** | Live transfer for emergencies and "I want a person": a heads-up text to the tech, warm or cold per the spike, in order through the ✅ people, fallback to an urgent alert. Settings: off / after hours / 24/7. | PRD sign-off (pulling V1.5 forward). The transfer spike. |

Paging calls (Avansa phoning a team member until someone claims an urgent
alert) were Phase 4. They moved to BACKLOG → Feature requests on 2026-11-08,
to be built only if the "unclaimed after 1 hour" metric shows Phase 2's
re-alerts aren't enough.

Each phase is useful on its own, and each ships as its own PR(s).

## Build now vs later

| When | What | Why |
|---|---|---|
| **Now** | **Phase 1**, in this order: (a) emergencies become escalations, with fixed safety wording and the confirming question; (b) duplicate-call merging; (c) email fallback once the Resend team exists | It closes the trust gaps already seen live (a missed 30044 alert, a gas smell treated like a tune-up). No new infrastructure. (a) and (b) aren't blocked; (c) waits only on Resend setup. |
| **Now, small** | **Transfer spike**: about half a day testing Vapi warm *and* cold transfer against David's phone (answer, no answer, voicemail, caller hangs up). Throwaway config, no product code. | The riskiest unknown in the plan, per the Vapi forum reports. Learning early whether it's reliable decides whether Phase 3 is worth building. |
| **Next** | **Phase 2, then 2b** | Multiple people and claiming matter once a real crew pilots. Its job runner also unblocks every PRD §8.5 follow-up (missed-call recovery, reminders, quote follow-ups, review requests), which are P0s. 2b closes the PRD P0 human takeover for chat. |
| **Later** | **Phase 3** | Build after Phase 2 (it needs the list) and only if the spike shows transfer is reliable. Needs PRD sign-off. |
| **Backlog** | **Paging calls** | They fix unclaimed alerts. Phase 2's re-alerts may be enough, so wait for pilot evidence. |

## Risks

- **Vapi warm-transfer behaviour.** Vapi cancels a transfer on no answer or
  voicemail and returns the caller to the assistant. The forums report
  unreliable voicemail detection and a fallback message that sometimes plays
  twice. Test with real phones (David's number) before any pilot turns it on.
- **False emergencies.** These are mitigated by the confirming question,
  editable symptom lists and the audit trail. Watch the first pilots' transfer
  logs.
- **Cost.** Vapi and the carrier keep billing for every minute of a
  transferred call, including the rings. The audit trail records transfer
  minutes, so per-business cost is visible before pricing decisions.
- **Hold time.** Three 15s rings plus briefings can approach 75s. The AI says so
  up front, and a hang-up still triggers the alert.
- **Texts to numbers in test setups.** Consent texts go to numbers the owner
  enters, not customer-given ones, but demo tenants may hold placeholder
  numbers. Respect the planned SMS test-mode guard (BACKLOG) if it exists by
  then.

## Resend setup (Phase 1 prerequisite)

1. **David:** create the Resend team "Avansa Front Office."
2. **Claude (Chrome):** add the domain `business.avansa.ai`, add its DNS
   records in Namecheap, confirm them with `dig`, then click Verify.
3. **David:** create a sending key restricted to that domain and paste it
   into `api/.env` and Railway. Following L27, no screenshots are taken while
   the key is on screen.
4. Unrelated cleanup: `mail.avansa.ai` in the assistant's Resend team is
   referenced by neither repo and is "Partially Failed." Delete it unless it
   was created on purpose.

## Open decisions (need David)

1. ~~**Job runner.**~~ **Decided and shipped 2026-11-08:** the in-process
   scheduler ported from the Avansa assistant (`app/services/scheduler.py`,
   ARCHITECTURE "Scheduled jobs"). Railway cron and Supabase pg_cron were
   rejected: they add a service or a database extension, and neither runs in
   the SQLite test suite.
2. **PRD updates.** Recommendation: add to PRD §11 the two escalation types,
   the people list with claiming, and "no callback time promised." Add to
   §13 a metric: "urgent escalations claimed within 15 min (business hours)."
   Move live transfer from V1.5 to V1 in ARCHITECTURE's status table when
   Phase 3 is approved.

## Sources

- Vapi warm transfer: https://docs.vapi.ai/calls/assistant-based-warm-transfer
- Vapi transfer and voicemail issues: https://support.vapi.ai/t/32941032/transfer-voicemail-problem
- PagerDuty acknowledge and escalation behaviour: https://community.pagerduty.com/ask-a-product-question-2/pager-duty-escalation-policy-adjustment-654
- Emergency triage by symptom: https://sagnikbhattacharya.com/blog/ai-answering-service-emergencies
- Cascade and warm transfer patterns: https://www.famulor.io/blog/ai-emergency-hotline-voice-agents-for-after-hours-dispatch
