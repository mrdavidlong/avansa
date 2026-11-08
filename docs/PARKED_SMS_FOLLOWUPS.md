# Parked: SMS + Follow-ups pipeline (missed-call recovery)

**Status:** parked, not on `main`. **Parked on:** 2026-06-21.
**Artifact:** [`docs/parked/sms_followups_pipeline.patch`](parked/sms_followups_pipeline.patch)
(generated from stash base `e9c3fc0`).

This was the third feature group in the "Night 2" stash. The other two groups —
**Admin onboarding** (create business + invite owner) and **Team management** —
were merged to `main`. This group was deliberately held back because it
**conflicts with SMS code we have since shipped** and has no payoff before we
have live call traffic.

---

## What it is

An outbound/inbound SMS pipeline whose headline use case is **missed-call
recovery**: when a phone call ends without a booking, automatically text the
caller a follow-up so the lead isn't lost, and capture their reply.

### Use cases it solves
- **Missed-call recovery.** Caller hangs up / no booking → queue a recovery SMS
  ("Sorry we missed you — here's how to book…"). This is the big one for home
  services, where a missed call is often a lost job.
- **Inbound SMS intake.** When the customer texts back, record the message as a
  `Conversation` + `Message` so the owner sees it in the Inbox and can reply.
- **Durable, retryable sending.** A `Followup` row is the unit of work; a
  background dispatcher loop picks up due rows, sends, and records success or a
  human-readable failure reason.

### What's in the patch
| File | Role |
|------|------|
| `app/services/followup_dispatcher.py` | Background loop that drains due `Followup` rows and sends them. |
| `app/services/messages.py` | Message-body templates (`render_missed_call_body`, …). |
| `app/services/sms.py` | **Rewrite** — Twilio-SDK sender, `send_sms(*, to, body, business)`, raises `SmsSendFailure`. |
| `app/api/v1/sms.py` | **Rewrite** — `/sms/twilio-webhook` inbound intake → Conversation/Message. |
| `app/api/v1/vapi.py` | End-of-call hook that creates a `missed_call_recovery` Followup. |
| `app/main.py` | Starts/stops the dispatcher loop in the app lifespan. |
| `pyproject.toml` | Adds the `twilio` dependency. |
| `tests/test_sms_pipeline.py` | Tests for the above. |
| `docs/SMS_AND_FOLLOWUPS_SETUP.md` | A2P 10DLC + Twilio setup guide. |

---

## Why it was parked (the conflict)

Since this work was written, `main` shipped its **own** SMS layer for the
`booking_link` booking mode + STOP/HELP opt-out compliance. The two collide:

| | Shipped on `main` | This parked work |
|---|---|---|
| `services/sms.send_sms` | `send_sms(to, body) -> SmsResult`, httpx, **never raises**, no-ops without creds. Called by the `send_booking_link` agent tool. | `send_sms(*, to, body, business) -> SmsSendResult`, Twilio SDK, **raises `SmsSendFailure`**. Called by the dispatcher. |
| `api/v1/sms.py` route | `POST /sms/inbound` — STOP/START/HELP **opt-out** (A2P compliance). | `POST /sms/twilio-webhook` — records inbound as a conversation. No opt-out handling. |

So `services/sms.py` and `api/v1/sms.py` cannot be merged mechanically — they
are two different implementations of the same module. Everything else in the
patch (dispatcher, templates, vapi hook, main.py wiring) is additive.

Note: `main` already carries the config flags this needs —
`settings.followup_dispatcher_enabled` and `settings.twilio_from_number` are in
`app/core/config.py`. Only the dispatcher *loop itself* lives in this patch.

---

## How to resurrect

> **2026-11-08:** a general scheduler now exists (`app/services/scheduler.py`,
> ARCHITECTURE "Scheduled jobs"). Don't revive `followup_dispatcher.py`'s own
> loop: make each follow-up a scheduler `kind` instead, so there's one loop.

**Recommended: rebuild the SMS module, reuse the rest.** Don't blindly apply the
two conflicting files. Instead:

1. Apply the additive parts cleanly:
   ```bash
   git apply --3way docs/parked/sms_followups_pipeline.patch
   ```
   `followup_dispatcher.py`, `messages.py`, `test_sms_pipeline.py`, the vapi hook,
   `main.py`, `pyproject.toml`, and the setup doc should apply. The two SMS files
   will reject (expected).

2. **Reconcile `services/sms.py` into one sender.** Keep `main`'s shipped
   `send_sms(to, body) -> SmsResult` contract (the `send_booking_link` tool and
   opt-out path depend on it). Give the dispatcher what it needs by either:
   - adding an optional `business` kwarg + a `raise_on_error` flag to the shipped
     `send_sms`, **or**
   - having the dispatcher call the shipped `send_sms` and translate a
     non-`ok` `SmsResult` into its failed-`Followup` bookkeeping.
   Either way, end with **one** `send_sms`.

3. **Merge the two inbound routes into one `api/v1/sms.py`.** Keep the shipped
   `/sms/inbound` STOP/START/HELP opt-out handling, and add the
   conversation-intake behavior (record inbound as `Conversation`/`Message`) for
   non-keyword messages. Opt-outs need no extra handling — `send_sms` checks the
   `sms_opt_outs` ledger itself and returns `status="opted_out"`.

4. Run `tests/test_sms_pipeline.py` **and** the shipped SMS/booking-link tests
   together; the integration is correct only when both pass.

The full original implementation also lives in `stash@{0}`
("wip-night-2-resumed") if you want to read it in context — but the patch above
is the durable copy; don't rely on the stash surviving.
