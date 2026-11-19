# SMS setup & A2P 10DLC registration

This covers outbound SMS in Avansa — today that's the AI texting a **phone**
caller their **booking link mid-call** (`send_booking_link`). The same Twilio
plumbing will later carry missed-call recovery and scheduled follow-ups.

## How it works

- One **shared Avansa-owned number** (`TWILIO_FROM_NUMBER`) sends for all pilot
  businesses. Per-business numbers are a later iteration.
- A business owner enables the feature in **Settings → Appointment Booking** by
  setting **Booking mode → "Send a booking link"** (`settings_json.booking_mode
  = "booking_link"`) plus a **Booking link URL** (`settings_json.booking_link_url`)
  pointing at their own scheduler (Calendly, Housecall Pro, a contact form, etc.).
- `send_booking_link` is **channel-aware** (keyed off `current_source`):
  - **Web chat** — there's nothing to text, so the tool returns the link for the
    agent to paste straight into the conversation. No phone number, no SMS, no
    Twilio. The tool log records `status="shared_in_chat"`.
  - **Phone call** — texting the link is the AI's primary action: it confirms
    the caller's number (sending to that same number unless they ask for a
    different one) and calls `send_booking_link`, which sends the SMS.
- For the phone path, the sent message is logged as an outbound `Message` on the
  conversation (shows in the Inbox) and consent is recorded on
  `customers.preferences_json`.

Code: `api/app/services/sms.py` (sender), `api/app/agents/tools/messaging.py`
(`send_booking_link`), `api/app/api/v1/sms.py` (inbound STOP/HELP),
`app.models.business_booking_link_url()` (the gate).

## Testing the feature

There are three tiers of "testing," from zero-setup to fully production-real.
Pick the lowest one that proves what you need. **For a demo you almost
certainly want Tier 1 or 2 — neither requires A2P, an EIN, or a legal entity.**

### Tier 1 — Logic & UX, no Twilio at all (default; use this for demos)

With no Twilio env vars set, `send_sms()` is a structured-log **no-op** that
returns `status="skipped_no_creds"` but otherwise runs the *entire* success
path: the agent decides to text, an outbound `Message` is written to the
conversation (visible in the Inbox), and consent is recorded on the customer.
The only thing that doesn't happen is a real text leaving the building. This is
enough to demo the behavior end-to-end.

**1. Enable + configure the feature in the admin UI**

   - Start the stack: `cd api && make dev`, and `cd web/app && pnpm dev`.
   - Open the dashboard → **Settings → Appointment Booking** tab.
   - In the **Booking mode** card, select **"Send a booking link"**, paste a
     **Booking link URL** (e.g. `https://calendly.com/your-business` — any valid
     `http(s)://` URL works), and click **Save**. The card shows a live preview
     of the exact text body.
   - This persists `settings_json.booking_mode = "booking_link"` and
     `settings_json.booking_link_url = "<your url>"`. The gate
     `business_booking_link_url()` only returns a URL (and only then is the
     `send_booking_link` tool exposed to the agent) when the mode is `booking_link`
     **and** the URL is set.

   Same thing via API (uses the dev-auth seed business, no token needed):

   ```bash
   curl -X PATCH http://localhost:8000/api/v1/business \
     -H 'Content-Type: application/json' \
     -d '{"settings_json": {"booking_mode": "booking_link",
          "booking_link_url": "https://calendly.com/your-business"}}'
   ```

   ⚠️ `settings_json` is replaced wholesale on PATCH — fetch the current
   `GET /api/v1/business` first and merge, or you'll drop other keys. The UI
   already merges for you, so prefer the UI.

**2. Exercise the agent in the chat widget**

   Open the chat widget (or `POST /api/v1/chat`) and play the caller: ask to
   book an appointment and give a mobile number when asked. The agent should
   offer to text the link and call `send_booking_link`. Then verify:

   - **Inbox**: the conversation shows an outbound message containing your URL
     and "Reply STOP to opt out."
   - **Logs**: a `sms.skipped_no_creds` line, and a `tool_logs` row for
     `send_booking_link` with `output_json.status = "skipped_no_creds"`.
   - **Consent**: the customer's `preferences_json.sms_consent` is populated
     (`basis: "verbal, inbound call"`).

**3. (Optional) run the automated tests** — these cover the gate, tool
   exposure, opt-out handling, the Vapi schema, and the success path, all with
   creds unset:

   ```bash
   cd api && make test  # or: pytest tests/agents/test_send_booking_link.py
   ```

### Tier 2 — Real text to your own phone, no A2P (Twilio trial)

To watch an actual SMS arrive without doing A2P registration, use a **Twilio
trial account**. Trial accounts can send to **verified** numbers only, and the
body gets a "Sent from your Twilio trial account" prefix — both fine for a
private demo.

1. Sign up at twilio.com, grab a trial number, and **verify your own mobile**
   under *Phone Numbers → Verified Caller IDs*.
2. Put the creds in `api/.env`:

   ```
   TWILIO_ACCOUNT_SID=ACxxxx…
   TWILIO_AUTH_TOKEN=…
   TWILIO_FROM_NUMBER=+1XXXXXXXXXX   # your trial number, E.164
   ```

3. Restart `make dev`. Now exercise the agent **over the voice path** —
   ⚠️ **the web chat widget will not send a real text.** `send_booking_link` is
   channel-aware (see "How it works"): in web chat (`current_source ==
   "web_chat"`) it returns the link inline with `status="shared_in_chat"` and
   never calls Twilio. A real SMS only goes out on the **phone-call path**
   (`run_vapi_tool_call`, source `vapi_inbound`). So place an actual Vapi call to
   your assistant, ask to book, and confirm your **verified** mobile as the
   number to text. You should get a real text, and the `send_booking_link`
   tool log `status` is `sent` with a Twilio message `sid`.
4. To test opt-out end-to-end, point the trial number's inbound webhook at
   `POST {WEBHOOK_URL}/api/v1/sms/inbound` (see Environment below) and reply
   **STOP** to the text — the next send to that number is refused.

> **Toll-free trial numbers:** a `+1800/888/…` trial number may reject SMS until
> toll-free verification is done. If sends fail with a permissions error, buy a
> regular **local (10DLC-capable)** trial number under *Phone Numbers → Buy a
> number* and use it as `TWILIO_FROM_NUMBER`.
>
> **Verified Caller IDs is a trial-only allowlist.** It gates which numbers a
> *trial* account may text, and is populated **only** by you manually adding a
> number and the recipient entering a code. Customer numbers never auto-populate
> it; once you upgrade + finish A2P (Tier 3) the restriction disappears entirely
> and this page becomes irrelevant.

### Tier 3 — Production traffic to arbitrary numbers

This is the only tier that needs **A2P 10DLC registration** (brand + campaign).
Required before you text real customers who haven't been verified in Twilio. See
the A2P section below — including whether you actually need an EIN.

## Environment

```
TWILIO_ACCOUNT_SID=ACxxxx…
TWILIO_AUTH_TOKEN=…
TWILIO_FROM_NUMBER=+1XXXXXXXXXX     # the registered 10DLC number, E.164
```

When these are unset (local dev), `send_sms()` no-ops with a log line, so call
and chat flows work without Twilio wired up.

In the Twilio console, set the number's **inbound message webhook** to
`POST {WEBHOOK_URL}/api/v1/sms/inbound` so STOP / START / HELP keywords are
honored. STOP writes an `sms_opt_outs` row for the (customer number, Avansa
number) pair, START deletes it, and `send_sms()` refuses any destination with a
standing opt-out — checked before the credential check, so the rule behaves the
same in dev as in prod.

**SMS test mode.** Businesses text customers by default. An owner who is
testing with fake or borrowed numbers turns test mode on
(`settings_json.sms_test_mode`, off unless explicitly `true`). `send_sms()`
then sends a customer text only to numbers on that business's Team & alerts
list; anything else returns `suppressed_test_mode` and is logged with its body,
not sent. Team texts (alerts, transfer heads-ups) aren't affected. The switch is
Settings → Team & alerts → Texts to customers. To try a customer
text on a real phone in test mode, add that phone to the team list. Details:
[features/customer-texts.md](features/customer-texts.md).

While every business shares one Avansa number, a STOP stops us texting that
person entirely; that matches the carrier, which blocks the pair regardless of
what we store. Once businesses have their own numbers, the same rows scope the
opt-out to the number the customer actually texted.

`send_sms()` also sets Twilio's `StatusCallback` to
`{WEBHOOK_URL}/api/v1/sms/status` on every send when `WEBHOOK_URL` is
configured — no separate Twilio-console setup needed, since it's a per-message
param, not a number-level webhook. This is how owner SMS alerts learn a
message Twilio *accepted* later came back `delivered` / `undelivered` /
`failed` (surfaced on the conversation page). Without `WEBHOOK_URL` set, alerts
still send — they just never learn what happened after Twilio accepted them.

## A2P 10DLC registration (required before real *public* traffic)

US carriers require Application-to-Person (A2P) 10DLC registration for automated
SMS. Do this **once** for the shared Avansa number. Start early — it gates a real
launch and typically takes about a week.

**You do NOT need this to demo** — Tier 1 (no creds) and Tier 2 (Twilio trial to
your own verified number) both work without any registration. Only register when
you're about to text real customers from a non-trial account.

### Do you need an EIN / a legal entity? — decision guide

Short answer: **for a demo, no. For a single real pilot, you can register as a
sole proprietor with no EIN and no legal entity. An LLC is optional and not on
the critical path.**

| Your situation | What to do | EIN? | Legal entity? |
| --- | --- | --- | --- |
| Just demoing, no real recipients | Tier 1 or Tier 2 above. Skip A2P entirely. | No | No |
| One pilot client, low volume | **Sole-proprietor A2P brand** | No (uses SSN/personal info) | No |
| Multiple clients / want higher throughput / look legit to carriers | **Standard A2P brand** | **Yes** | Yes (LLC or similar) |

Notes that make this concrete:

- **Sole-proprietor brand**: registers with your *personal* identity (name,
  address, SSN or equivalent). No EIN, no company required. The trade-off is a
  **low throughput cap** (roughly ~1 message/segment per second, on the order of
  ~1,000 segments/day to T-Mobile) and a single campaign — but that's far more
  than enough for one pilot doing mid-call booking links. Vetting can take a bit
  longer than standard.
- **Standard brand**: requires a registered business + **EIN**. Higher
  throughput, multiple campaigns, and carriers trust it more. This is the
  eventual target once Avansa has paying customers.
- **Getting an EIN itself is free and instant** from the IRS once you *have* an
  entity — the cost/effort is forming the entity (an LLC is ~$100–300 and a day
  of paperwork depending on state).

**Recommendation for where this project is right now** (no client, undecided on
continuing): **don't form an entity yet.** Demo with Tier 1/Tier 2. If a pilot
materializes and wants real texts, do a sole-proprietor A2P brand (no EIN). Form
an LLC + standard brand only once you're committed and have a paying client —
it's cheap, but it's avoidable overhead until then, and nothing in the codebase
or the a16z demo depends on it.

### The registration steps (when you're ready)

1. **Register a Brand** — your identity (sole-proprietor with personal info, or
   standard with business name + EIN per the table above). Standard brand
   vetting is usually near-instant to a few hours.
2. **Register a Campaign** — the use case ("Customer Care" / mixed), sample
   messages, and how customers opt in. Campaign vetting is typically **1–3
   business days**; can stretch to a week+ if flagged.
3. **Associate the phone number** with the approved campaign.

**Realistic end-to-end: ~1 week.**

### Alternative: toll-free verification (what we actually did)

If you have a **toll-free** number (e.g. an `+1888…` from a Twilio trial), you
verify it via **toll-free verification** instead of a 10DLC brand + campaign —
it's a single form, not the two-step brand/campaign flow. For a zero-entity
sole proprietor it's actually the better path: **no EIN, no LLC** (register under
your personal legal name), and it carries **higher throughput** than the
sole-proprietor 10DLC brand. Review is typically a **few days to ~2 weeks**.

Submit it from Twilio console → the number → *Regulatory Information* tab →
**Messaging toll-free verification**. The fields, with the values that worked for
the shared Avansa number `+18886188356`:

| Field | Value / guidance |
| --- | --- |
| Legal entity name | Your full legal name (sole proprietor) — must match your ID |
| Business Type | **Sole Proprietor** |
| Business DBA | Your public-facing name (e.g. `Avansa`) |
| Website URL | Your **homepage** (`https://avansa.ai/`) — reviewers open it to confirm what the business does; a privacy page alone gets kicked back |
| Opt-in type | **Verbal** (consent is collected on the inbound call) |
| Proof of consent (opt-in) | **URL-validated field — must be a URL, not prose.** Use `https://avansa.ai/privacy#sms` (the messaging-consent section of the privacy policy). The literal **verbal script** goes in the free-text *Use case description* field instead — see below. |
| Use case category | Customer Care |
| Sample message | A real message body with a **real** booking link (not `example.com`) + "Reply STOP to opt out" |
| Help Message Sample | e.g. `Avansa: For help, email support@avansa.ai or call (888) 618-8356. Msg & data rates may apply. Reply STOP to unsubscribe.` |
| Privacy Policy / Terms URLs | `https://avansa.ai/privacy` / `https://avansa.ai/terms` |

**Verbal consent script** — the "Proof of consent" field only accepts a URL, so
the script lives in the free-text **Use case description** field, which has a
**500-char limit**. Keep the quoted script verbatim (that's what 30511 requires)
and trim the framing. It's kept in sync with `concierge.j2`'s `booking_link`
voice branch:

> Caller phones the business to book and verbally gives their mobile number. The
> AI receptionist asks consent verbatim: "I can text you a booking link at this
> number so you can pick a time — is that okay? You'll get a one-time text from
> Avansa with your booking link. Message and data rates may apply, and reply STOP
> to opt out or HELP for help. Is it alright if I text you?" SMS sent only after
> the caller agrees. Transactional only (booking link); no marketing.

Put reviewer-facing context (consumer-initiated call, low volume, STOP/HELP
honored, `privacy#sms` link) in the separate **Additional information** field —
don't duplicate the script there.

**Rejection-avoidance checklist** (these are what reviewers click):

- The website, privacy, terms, and proof-of-consent URLs must all be **live**
  before you submit. The privacy policy needs an SMS/messaging section that
  states the opt-in basis, "msg & data rates may apply", STOP/HELP, and the line
  *"No mobile information will be shared with third parties or affiliates for
  marketing or promotional purposes."*
- The site's self-description must **match the form's business type** — don't
  claim "Inc." on the site while registering as a Sole Proprietor. Conversely,
  the site must **affirmatively confirm** the sole-proprietor identity: a
  company-looking site with no link between the DBA and your legal name triggers
  **error 30530 (Entity Misclassification / Legal Entity Type Mismatch)**. We
  added *"Avansa is a sole proprietorship operated by Hon Seng David Long,
  Bellevue, WA."* to the landing footer and the privacy/terms Contact sections so
  the reviewer can reconcile legal name ↔ DBA ↔ entity type.
- **Legal entity name must match your government ID exactly** (same spelling and
  order) — for a sole proprietor this is your personal legal name, and a
  mismatch also trips 30530.

**Resubmission history:** the first submission (June 2026) was rejected for
**30530** (site read as a company with no sole-proprietor disclosure) and
**30511** (proof-of-consent was only a privacy URL, no spoken script). Both fixed
per the two items above; resubmit within Twilio's 7-day window for the priority
queue.

**While in review:** the number can't deliver — real sends return Twilio
**error 30032** ("toll-free number not verified"), so demos stay on Tier 1/2.
The red "verification required" banner persists until *approved*; ignore it and
don't delete the pending verification. The "add emergency address / $75" nag is
safe to ignore for an outbound-SMS-only number (the charge only applies to a 911
call placed from the number).

## Consent & compliance

Registration alone isn't enough — A2P requires **documented opt-in**. Our basis
is strong: the caller provides their number on a call *they* initiated and
verbally agrees to the text. We:

- record consent on `customers.preferences_json.sms_consent`
  (`{granted_at, basis: "verbal, inbound call"}`) when we send;
- include **"Reply STOP to opt out"** in every message;
- honor STOP / START / HELP via `POST /api/v1/sms/inbound`.

## Not yet built

- Missed-call SMS recovery and the scheduled `Followup` dispatcher (the
  `Followup` model and `followup_dispatcher_*` settings exist as scaffolding).
- Two-way conversational SMS intake.
- Per-business numbers / per-business A2P registration.
