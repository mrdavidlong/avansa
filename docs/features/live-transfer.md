# Live transfer

## What it is

On a phone call, when the caller confirms an emergency or asks for a person,
the AI puts them through to someone on the team, live, instead of only taking
a message. The team's phones ring one at a time; whoever picks up hears who's
calling and why, and presses 1 to take it. If nobody does, the caller is told
the team was alerted and everyone on the alert list gets the urgent alert.

**Status:** built, **off for every business**. The first real-call test
(2026-11-18) dropped the call at the handover; the fix (Vapi's own transfer to
a bridge number) is merged and the bridge number is set up in prod
(2026-11-19), but it needs a real-call re-test before anyone turns it on. See [BACKLOG](../BACKLOG.md), "Try live
transfer on a real call".

## Who it's for and why

An HVAC or plumbing owner whose customer has a gas smell or a burst pipe at
night. A callback in 20 minutes is the weak option if a tech is awake now.
Owners pick when it applies: never, after hours only (during the day the
caller already rang the office), or always.

## How people use it

1. **Owner:** Settings → Team & alerts. Tick "Takes live emergency calls" for
   up to three people, then choose "Put callers through live":
   - **Emergencies:** Off, After hours only, or Any time, day or night
     (`settings_json.live_transfer`).
   - **Caller asks to talk to a person:** Off or After hours only
     (`settings_json.live_transfer_person`). No "any time" on purpose: a
     routine request during the day is a text, not a ring on someone's cell.

   Anything else (a complaint, a callback request, something the business
   doesn't do) is always a text. Saving redeploys the phone assistant: the
   tool appears when either setting is on, and the prompt names only the
   cases that are on.

   | Caller | Business closed | Business open |
   |---|---|---|
   | Emergency | Rings if Emergencies is After hours or Any time | Rings only if Any time |
   | Wants a person | Rings if After hours only | Text |
   | Anything else | Text | Text |

   Recommended: Emergencies **Any time**, "wants a person" **Off** or **After
   hours only**. The two were one setting until 2026-11-19 (decision: an
   emergency is worth ringing a cell any time; a routine request isn't).
2. **Caller:** describes an emergency; the AI confirms it, reads any safety
   instruction, gets their name and number, then says it's connecting them.
   They hear "Connecting you to the on-call team now…" and hold while the
   team's phones ring.
3. **Team member:** their phone rings from the business's Avansa line. As it
   rings they get a text: "Mike's HVAC: incoming Avansa transfer from Jane
   Doe - burst pipe. Answer the call from (425) 555-0100 and press 1 on the
   call." They answer, hear "Avansa call for Mike's HVAC. Jane Doe has an
   emergency: burst pipe. Press 1 to take the call.", press 1, and are
   connected. Texting "1" back instead gets a reply saying to press 1 on the
   call.
4. **Nobody answers** (15 seconds each, up to three people): the caller hears
   that the team was alerted, and the whole alert list gets the urgent alert
   with claim links. The conversation page shows every ring and its outcome.

## How it works

```
caller ── Avansa line ── Vapi (AI) ──transfer_to_team──▶ our API
                                                         │ 1. flag escalation (no texts), save state "handing_over"
                                                         │ 2. POST call.monitor.controlUrl {"type":"transfer", bridge}
caller ── Vapi's <Dial> ──▶ bridge number ──voice webhook──▶ POST /transfer/inbound
                                                         │ match by caller number → "Connecting you…"
                                                         │ <Dial timeout=15><Number url=screen statusCallback=ringing>
team phone rings ──ringing callback──▶ /ringing: heads-up text (once)
team answers ──▶ /screen: "Press 1" ──▶ /screen-result: 1 connects, else hang up
ring ends ──▶ /after: hang up if connected, else next person, else fallback + urgent alert
```

- **The handover must be Vapi's own transfer.** Redirecting the live Twilio
  call ourselves made Vapi hang it up the moment its audio stream stopped
  (2026-11-18 test). So `transfer_to_team`
  ([`app/agents/tools/transfer.py`](../../api/app/agents/tools/transfer.py))
  asks Vapi, through the call's live-control URL, to transfer the caller to
  Avansa's **bridge number**. Our script answers that leg immediately, so
  Vapi's own transfer limits (no ring timeout, drops unanswered calls) never
  apply. `hand_call_to_bridge` in
  [`app/services/live_transfer.py`](../../api/app/services/live_transfer.py).
- **Matching the bridge leg.** Vapi keeps the caller's number as caller ID, so
  `find_handover` matches Twilio's `From` against the number saved when the
  transfer began (or the business's Avansa line, in case Vapi shows that).
  Only transfers still handing over, from the last 2 minutes
  (`HANDOVER_SECONDS`), count. An unmatched call is logged
  (`live_transfer.bridge_unmatched`) and ended politely.
- **When it's allowed:** `transfer_allowed_now(business, trigger)` in
  `app/services/live_transfer.py` picks the emergency or the "wants a person"
  setting by the call's trigger; otherwise the tool says a transfer isn't
  available and the AI uses `handoff_to_human` (a text alert).
- **Ringing** ([`app/api/v1/transfer.py`](../../api/app/api/v1/transfer.py)):
  at most 3 people (`MAX_PEOPLE`), 15 seconds each (`RING_SECONDS`, under
  carriers' ~20s no-answer forwarding, so a forwarded cell can't loop back
  into the AI), from the business's Avansa line. Business lines, Avansa's
  numbers and the bridge number are never rung (`own_numbers`).
- **Heads-up text** goes out on Twilio's `ringing` status callback, not when
  the ring is requested, so nobody is told to answer a call that never
  reaches them. Only to people who replied YES to alert texts.
- **Audit trail:** `conversations.state_json["live_transfer"]`: who will be
  rung, each attempt's outcome (`ringing`, `accepted`, `no_answer`,
  `declined`) and whether it was texted, and the status (`handing_over`,
  `ringing`, `connected`, `nobody_answered`, `handover_failed`).

## Guardrails

- **One escalation, not two.** While a transfer is handing over, ringing or
  connected, `handoff_to_human` refuses (no second alert while phones ring),
  and a second `transfer_to_team` does nothing.
- **Callback details first.** If the name (placeholders like "unknown" count
  as none) or callback number is missing, `transfer_to_team` sends the AI back
  to ask once; on the next try it goes through regardless, so a caller who
  won't say is never stuck.
- **If Vapi refuses the transfer**, the caller stays with the AI, the whole
  list gets the urgent alert, and the AI says so.
- **If the caller never reaches the bridge** (hung up during the handover,
  or the leg didn't match), a scheduled check 2 minutes later
  (`check_handover` in
  [`app/services/escalation_jobs.py`](../../api/app/services/escalation_jobs.py))
  marks it `handover_failed` and sends everyone the urgent alert.
- Every Twilio request is signature-checked; the conversation id in the path
  only selects the transfer.
- Screening (press 1) keeps voicemail from ever "taking" a call.

## The bridge number

**What it is.** A phone number Avansa owns that no customer ever dials. When
the AI decides to transfer, Vapi passes the caller to this number, like a
receptionist handing a call to an internal extension. Calls to the bridge
number run our ring-the-team script (`POST /api/v1/transfer/inbound`)
instead of the AI. One bridge number serves every business: the script works
out which business and caller it is from the caller's number (see "Matching
the bridge leg" above).

**Prod today:** (888) 618-8356, the toll-free number. Set up 2026-11-19:
its Voice webhook points at the transfer script, and Railway has
`LIVE_TRANSFER_BRIDGE_NUMBER=+18886188356`. The same number is also
`TWILIO_FROM_NUMBER`, the shared number alert and booking-link texts come
from. Its SMS webhook (`/api/v1/sms/inbound`) is unchanged; calls and texts
are configured separately on a Twilio number, so the two jobs don't clash.
Before this, a call to it played Twilio's demo greeting.

**Why it can't be the business's own Avansa number.** A phone number does one
thing when it's called. Each business's Avansa line (Mike's HVAC: (425)
534-5024) is set to "answer with the AI" (its voice webhook is Vapi). If it
were also the bridge, Vapi's transfer would ring that same number, and the AI
would answer its own transfer instead of the team. Pointing the line at our
script instead would stop customers reaching the AI at all. The handover needs
a second number whose only job is ringing the team.

**Why there's a bridge at all.** Two simpler options failed or can't work:

- *Taking the call away from Vapi ourselves* (a Twilio redirect, the first
  build): Vapi saw its audio stream stop and hung the call up within a second
  (real-call test, 2026-11-18).
- *Vapi transferring straight to a team member's cell:* on Twilio numbers it
  has no ring timeout (a cell that forwards to voicemail or back to the
  business line would loop) and ends the call when nobody answers, so there's
  no "next person" and no fallback.

With the bridge, Vapi does the transfer it supports, to a number that answers
instantly (our script), and our script keeps the 15-second rings, screening
(press 1), next person, and fallback.

**Trade-offs of the toll-free bridge, and the long-term plan.**

- *Cost:* the bridge leg stays up for the whole transferred conversation.
  Toll-free inbound is about 2¢ a minute versus about 1¢ for a local
  number, so a 10-minute emergency call costs about 20¢ instead of 10¢.
  Negligible at pilot volume.
- *Shared with texting:* someone who calls back the number that texted them
  reaches the bridge, matches no transfer, and hears "Sorry, this call
  couldn't be connected. Please call the business back." That's no worse than
  the old Twilio demo greeting, but it's not a real answer either.
- *Long term:* once live transfer is on for real customers, buy a dedicated
  local number (about $1.15 a month) just for the bridge, and give the
  toll-free number a proper voice answer for callbacks (for example, "This
  number only sends texts; call your service provider directly"). Switching is
  config only: point the new number's Voice webhook at the transfer script,
  change `LIVE_TRANSFER_BRIDGE_NUMBER` on Railway, then point the toll-free
  number's Voice webhook elsewhere. No code change. Tracked in
  [BACKLOG](../BACKLOG.md), "Dedicated live-transfer bridge number".
- *Scale:* one bridge handles any number of transfers at once (each is its own
  call), so it doesn't need one number per business.

## Setup and operations

1. A Twilio number for the bridge, shared by every business. Its Voice
   webhook ("A call comes in", POST): `https://api.avansa.ai/api/v1/transfer/inbound`.
   Prod: (888) 618-8356 (see "The bridge number").
2. `LIVE_TRANSFER_BRIDGE_NUMBER` (E.164) on the API (Railway). Without it the
   tool reports a transfer isn't available and the AI uses `handoff_to_human`.
3. `WEBHOOK_URL` set (it is in prod). Vapi's live call control is on by
   default (`monitorPlan.controlEnabled`); don't turn it off.
4. Never point a business's Avansa line at the transfer script, and never use
   one as the bridge (see above).

## Known limits

- Not yet proven on a real call with the bridge: BACKLOG P1 "Try live transfer
  on a real call".
- No warm briefing by voice beyond the screening message.

## Tests

[`api/tests/test_live_transfer.py`](../../api/tests/test_live_transfer.py):
when it's allowed and who is rung; the tool's fallbacks, handover and its
failure; asking once for missing details; the double-escalation guard;
matching the bridge leg (caller number, Avansa line, stranger, stale, repeat);
the ringing-callback text; the 2-minute handover check; screening, press 1,
other keys, next person, nobody answered; signature and 404; the texted-"1" reply; the setting and
where the tool is offered.

## History

- Plan: [plans/escalation.md](../plans/escalation.md), Phase 3.
- Built 2026-11-08 (redirect-based handover).
- 2026-11-18: real-call test failed (call dropped at handover, double
  escalation, early heads-up text); fixed by moving the handover to Vapi's
  transfer to a bridge number (PR #121).
- 2026-11-19: bridge set up in prod on the toll-free (888) 618-8356.
- 2026-11-19: re-test blocked by Twilio's concurrency limit (see BACKLOG).
- 2026-11-19: setting split into emergencies (off / after hours / any time)
  and "wants a person" (off / after hours).
