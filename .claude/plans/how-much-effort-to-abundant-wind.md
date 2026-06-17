# Plan: Text a booking link via SMS during a live AI phone call (V1)

## Context

Today the AI receptionist (Vapi voice) can capture a lead during a call but
**cannot send the caller anything**. `create_booking` even tells the caller "a
confirmation will be sent" — aspirational text with no SMS path behind it
(`booking_tools.py:768`). For pilots running in **lead-capture mode** (booking
toggle OFF, no Google Calendar / CRM connected), the natural next step is: while
still on the phone, the AI texts the caller a link so they can self-schedule on
the tools the business *already* uses (Calendly, Housecall Pro, their website
form).

Confirmed scope decisions:
- **Link target:** an **owner-provided URL** pasted in Settings. We do not build
  a hosted scheduling page and we never fabricate availability we don't have.
- **Sending number:** **one shared Avansa-owned 10DLC number** + one A2P
  campaign covers all pilots. `TWILIO_FROM_NUMBER` already exists in global
  config. Per-business numbers are a later iteration.

The infrastructure is mostly *scaffolded but unwired*: Twilio creds exist in
`Settings` (`config.py:99-101`), the `Followup` model has an `sms` channel, the
`Message` model has `direction=out`, and `Conversation.channel` already allows
`sms`. There is **no** `services/sms.py`, no agent SMS tool, and no settings UI
for it. The webhook tool-dispatch path (`vapi.py` → `run_vapi_tool_call` →
`tool_map` in `graph.py:263`) is the clean insertion point for a new tool.

**Effort estimate: ~2–3 focused days of build.** The long pole is **not code** —
it's A2P 10DLC registration lead time (see below), which should start in parallel
immediately.

---

## The A2P question (answered first, because it gates launch)

To send SMS from an automated system to US numbers you must register **A2P
10DLC** (Application-to-Person, 10-digit long code). This is a carrier
requirement, enforced by Twilio.

**Process (3 steps, done once for the shared Avansa number):**
1. **Register a Brand** — Avansa's legal identity: business name, EIN, address,
   contact. Standard brand vetting is usually **near-instant to a few hours**.
2. **Register a Campaign** — the use case ("Customer Care" / mixed), sample
   messages, and a description of how customers opt in. Campaign vetting is
   typically **1–3 business days**; can stretch to a week+ if flagged.
3. **Associate the phone number** with the approved campaign.

**Realistic end-to-end: ~1 week.** Occasionally longer. Plan for it.

- **Alternative — toll-free verification:** if using a toll-free number instead
  of 10DLC, verification historically takes **1–3 weeks** (slower). Unverified
  traffic is heavily throttled/blocked. 10DLC is the better fit here.
- **Sole-proprietor brands** (no EIN) register too but get low throughput caps
  and can take a bit longer.
- **Consent is the real compliance gate, not just registration.** You need
  documented opt-in. Our basis is strong: the customer gives their number on a
  call *they* initiated and verbally agrees to the text. We must (a) log that
  consent and (b) include opt-out language ("Reply STOP to opt out") in the
  message. A `STOP`/`HELP` inbound handler is required to stay compliant.

**Action:** start Brand + Campaign registration now, in parallel with the build.
The code can be developed and tested against Twilio test creds / a magic test
number before the campaign is approved.

---

## Settings page configuration (what the business owner sets)

Add a **"Text customers a booking link"** card. Best home is the **Availability
tab** (`settings-tabs.tsx`, `AvailabilityTab`), directly under the existing
"Online booking" toggle — it is the lead-capture counterpart to that toggle and
shares the same `business.settings_json` + `syncToVapi()` save pattern already
used for `booking_enabled`.

Owner-facing fields (persisted in `business.settings_json`):

| Field | Key | Notes |
|-------|-----|-------|
| **Text a booking link** (toggle) | `sms_booking_link_enabled` | Master on/off. Default OFF. |
| **Booking link URL** | `booking_link_url` | Required when toggle on. Their Calendly / scheduling page / contact form. Validate it's an http(s) URL. |
| **Message preview** (read-only) | — | Show the exact template that will send, so there are no surprises: `"Hi {name}, it's {business}. Book your appointment here: {url}. Reply STOP to opt out."` |
| **Texting status** (read-only badge) | — | Surfaces whether the shared Avansa number's A2P campaign is live, so the owner knows texting actually works. Driven by a config flag, not owner-editable. |

The tool is exposed to the AI **only when** `sms_booking_link_enabled` is true
**and** `booking_link_url` is set — mirroring how booking tools are gated on
`business_booking_enabled()`. Don't surface a half-configured capability.

---

## Implementation

### 1. SMS sending service — `api/app/services/sms.py` (new)
- Single async function `send_sms(to: str, body: str) -> SmsResult`.
- Use `httpx` (already a dep) against the Twilio REST API, or the `twilio` SDK —
  prefer raw `httpx` POST to avoid a new dependency and stay async.
- Reads `settings.twilio_account_sid / twilio_auth_token / twilio_from_number`.
- If creds are unset (dev), no-op + structured log (mirrors how missing keys are
  handled elsewhere) so local calls don't crash.
- Normalize/validate `to` to E.164; reject obviously bad numbers.

### 2. Agent tool — `send_booking_link` in `api/app/agents/tools/messaging.py`
- New `@tool async def send_booking_link(customer_phone: str = "") -> str`.
- Pulls business + booking URL from `current_business_id` / `db_session` context
  (same pattern as `handoff_to_human`). Falls back to the conversation's
  `customer.phone` when the model doesn't pass one.
- Guards: refuse if `sms_booking_link_enabled` false or `booking_link_url`
  missing → return an instruction telling the agent to take a message instead
  (defense-in-depth, same spirit as the server-side booking-tool refusal in
  `vapi.py:287-298`).
- Renders the template, calls `send_sms`, and:
  - writes a `tool_logs` row via `write_tool_log`,
  - persists an outbound `Message` (`direction="out"`, `sender_type="ai"`) on the
    conversation so the text shows up in the Inbox thread,
  - logs consent (timestamp + "verbal, inbound call") on the lead/conversation
    `state_json`.
- Returns a short confirmation string for the agent to read back: "Sent! You
  should get a text from us in a few seconds."

### 3. Register the tool in both runtimes
- Add to `get_tools()` in `tools/__init__.py` — **available in lead-capture
  mode** (and harmless to also offer when booking is on). Gate inclusion on the
  settings flag passed through from the caller.
- Add the Vapi function schema in
  `agent_config_service.render_vapi_assistant()` (alongside `handoff_to_human`,
  ~`agent_config_service.py:442`), included only when the SMS flag + URL are set.
- Add `send_booking_link` to the `tool_map` in `graph.py:263` so
  `run_vapi_tool_call` can dispatch it, and add the same server-side refusal
  guard used for disabled booking tools.

### 4. System-prompt guidance
- In the prompt builder, add a line (active only when the tool is enabled):
  *"If the caller wants to book and we don't schedule directly, offer to text
  them the booking link and call `send_booking_link` once they say yes and
  confirm their number."* Keeps the model from inventing links or texting
  without consent.

### 5. Inbound STOP/HELP compliance — `api/app/api/v1/sms.py` (new, small)
- A Twilio inbound webhook endpoint. Handle `STOP/UNSUBSCRIBE` (record opt-out,
  suppress future sends to that number) and `HELP`. This is required for A2P
  compliance, independent of any conversational replies (which are out of scope
  for this slice).
- Store opt-outs on the `Customer` (e.g. `preferences_json.sms_opt_out`); the
  send path checks it before sending.

### 6. Settings UI
- Add the card described above to `AvailabilityTab` in `settings-tabs.tsx`,
  reusing the `updateBusiness({ settings_json })` + `syncToVapi()` flow already
  used by the booking toggle (`settings-tabs.tsx:508-537`).

### 7. Config / docs
- Document the shared-number model and the new `settings_json` keys in
  `.env.example` and `CLAUDE.md` (booking-toggle section already documents the
  settings_json pattern — extend it).
- Create the referenced-but-missing `docs/SMS_AND_FOLLOWUPS_SETUP.md` with the
  A2P steps above.

### Critical files
- `api/app/services/sms.py` *(new)*
- `api/app/agents/tools/messaging.py`
- `api/app/agents/tools/__init__.py`
- `api/app/agents/config/agent_config_service.py` (~`:442`)
- `api/app/agents/graph.py` (~`:263`, tool_map + guard)
- `api/app/api/v1/sms.py` *(new — inbound STOP/HELP)*
- `web/app/app/settings/settings-tabs.tsx` (`AvailabilityTab`)
- `.env.example`, `CLAUDE.md`, `docs/SMS_AND_FOLLOWUPS_SETUP.md`

### Out of scope (don't build now)
- Hosted scheduling page / fake availability (we text the owner's URL).
- Two-way conversational SMS / AI intake over SMS (the PRD's missed-call
  recovery flow — separate, larger slice).
- Per-business numbers and per-business A2P registration.
- The general `Followup` dispatcher (this is a real-time, in-call send, not a
  scheduled follow-up — though we reuse the `Message`/consent plumbing).

---

## Verification

1. **Unit / smoke (per CLAUDE.md conventions):**
   - `send_sms` builds the correct Twilio request and no-ops cleanly with unset
     creds.
   - `send_booking_link` refuses when the flag is off or URL missing; on success
     writes a `tool_logs` row, an outbound `Message`, and a consent marker;
     respects an opt-out flag.
   - `render_vapi_assistant` includes/excludes the `send_booking_link` schema
     based on the settings flag + URL (assert on the rendered dict).
2. **Local end-to-end (dev, no real Twilio):**
   - Seed Mike's HVAC, set `booking_enabled=false`, set `booking_link_url`, flip
     the new toggle on in Settings.
   - Drive the chat widget (or `POST /api/v1/vapi/webhook` with a `tool-calls`
     payload for `send_booking_link`) and confirm: tool runs, `send_sms` log
     line shows the rendered message, an outbound `Message` appears in the Inbox
     thread.
3. **Staging with real Twilio (once A2P campaign approved):**
   - Real call → ask to book → AI offers to text → confirm a real SMS arrives
     from the shared number with the link and STOP language.
   - Reply `STOP` → confirm opt-out recorded and subsequent sends suppressed.
4. **Regression:** with the SMS flag OFF, confirm the Vapi assistant schema and
   tool_map behave exactly as today (no new tool exposed).
