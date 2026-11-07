# Vapi Setup — Voice AI for Avansa Businesses

This guide explains how Vapi voice calling works in Avansa and how to configure it for local development or a new business.

---

## How it works

```
Incoming call
      │
      ▼
Twilio number imported into Vapi (one per business)
      │
      ▼
Vapi AI assistant (configured per business)
      │  tool-calls
      ▼
POST /api/v1/vapi/webhook   ←── WEBHOOK_URL must be reachable
      │
      ▼
run_vapi_tool_call
(create_lead, get_availability, create_booking, update_lead_intake, …)
      │
      ▼
Postgres DB  →  Dashboard (leads, bookings pages)
```

Each business gets its own Vapi assistant. The assistant's system prompt, tools, and voice are generated from the business's settings and pushed to Vapi automatically.

---

## Prerequisites

- A [Vapi](https://vapi.ai) account with a private API key. The Avansa
  workspace is owned by **`dhslong@gmail.com`** — sign in at
  [app.vapi.ai](https://app.vapi.ai) with **Continue with Google** using that
  account (not `david@avansa.ai`, which owns the Google Cloud / Workspace side).
- For local development: an ngrok tunnel so Vapi can reach your local API server

---

## One-time setup (local development)

### 1. Get your Vapi API key

Avansa uses **separately named private keys per environment** for clearer
audit logs and independent revocation. Don't use the auto-issued "Default"
key for either env — create named ones:

1. Log in to [app.vapi.ai](https://app.vapi.ai).
2. Click your account name (top right) → **API Keys** → **+ Add Key** (under **Private API Keys** — server-side).
3. Fill in:
   - **Name:** `Avansa-Dev` (or `Avansa-Prod` when creating the prod key)
   - **Allowed Origins:** leave empty — this is a server-side key called from the API backend; no browser origin to whitelist.
   - **Allowed Assistants:** leave empty for now (= all assistants in the workspace). Tighten to specific IDs once dev and prod assistants are separated — see **Allowed Assistants hardening** below.
   - **Transient Assistant:** **OFF**. Avansa always resolves saved `vapi_assistant_id`s — never creates inline assistants. Disabling closes a capability you don't use (least privilege).
4. **Create Private Token** → click the **eye** to reveal → copy → paste into the matching env file (`api/.env` for dev, Railway `VAPI_API_KEY` for prod).
5. Leave the auto-issued "Default" / "Private Key" row alone (Vapi may not let you delete it). Just don't reference it anywhere.

### 2. Install ngrok

Vapi needs a publicly reachable URL to send tool-call requests to your local server.

```bash
brew install ngrok/ngrok/ngrok
```

Sign in at [ngrok.com](https://ngrok.com) and authenticate:

```bash
ngrok config add-authtoken <your-ngrok-auth-token>
```

### 3. Add env vars to `api/.env`

```env
VAPI_API_KEY=<your Vapi private key>

# ── Webhooks ──────────────────────────────────────────────────────────────────
# Public base URL of this API server, no trailing slash.
# Shared by Vapi tool-call server and Google Calendar push notifications.
# Local dev: set to your ngrok tunnel, e.g. https://abc.ngrok-free.app
# Production: set to the deployed API origin, e.g. https://api.avansa.ai
WEBHOOK_URL=https://<your-ngrok-subdomain>.ngrok-free.app
```

You'll fill in `WEBHOOK_URL` after starting ngrok (step 4 below).

---

## Daily dev loop

### Step 1 — Start ngrok

In a dedicated terminal:

```bash
ngrok http 8000
```

Copy the `https://` forwarding URL (e.g. `https://abc123.ngrok-free.app`) and update `api/.env`:

```env
WEBHOOK_URL=https://abc123.ngrok-free.app
```

Then restart the API server so it picks up the new value.

### Step 2 — Start the API

```bash
cd api
make dev
```

Runs on `http://localhost:8000`. Vapi tool-call requests arrive at `WEBHOOK_URL/api/v1/vapi/webhook`.

### Step 3 — Start the dashboard

```bash
cd web/app
pnpm dev
```

Open `http://localhost:3000`.

---

## Connecting a business to Vapi (dashboard)

Once the API is running and `WEBHOOK_URL` is set, connect a business through the dashboard:

1. **Settings → Concierge Agent**
2. Toggle **Voice Agent** to enabled
3. Enter the **Greeting** (what the AI says when it picks up), **Tone**, and any custom **Instructions**
4. Click **Save** — this automatically pushes the assistant config (system prompt, tools, voice, webhook URL) to Vapi
5. Under **AI Phone Number**, enter an area code and click **Get Your AI Phone Number**
   - Avansa buys a local number in its Twilio account (that area code, else the
     business phone's, else nearby) and imports it into Vapi, linked to the assistant.
     Business numbers live in Twilio, not as free Vapi numbers — see
     ARCHITECTURE.md §9 for why
   - The number appears in Settings once provisioned

Any time you save Concierge Agent settings while the voice agent is enabled, the updated config is pushed to Vapi automatically. No manual deploy step needed.

### Bulk-provision via script (`provision_phones.py`)

For a fresh Vapi workspace with multiple seeded businesses, dashboard-clicking
each number is tedious. `api/scripts/provision_phones.py` mirrors the runtime
`POST /api/v1/agents/provision-phone` endpoint but iterates across every
business in the DB:

```bash
cd api

# Local dev — provision for every business missing a number
.venv/bin/python scripts/provision_phones.py

# Prod — same script, prod env (env-file pattern keeps secrets off shell history)
env $(grep -v '^#' .env.prod | xargs) .venv/bin/python scripts/provision_phones.py

# Just one business
.venv/bin/python scripts/provision_phones.py --business-id 22222222-2222-2222-2222-222222222226

# Preferred area code (default: each business phone's area code, then nearby)
.venv/bin/python scripts/provision_phones.py --area-code 425

# Move businesses still on legacy free Vapi numbers onto Twilio numbers
# (their number changes; the free one is deleted only after the new one works)
.venv/bin/python scripts/provision_phones.py --replace-free-vapi

# Dry-run before spending money
.venv/bin/python scripts/provision_phones.py --dry-run
```

**Idempotency:** a business is "already provisioned" only when all three of
`settings_json.vapi_phone_number`, `vapi_phone_number_id` and
`twilio_phone_number_sid` are present. A display-formatted number without ids
is treated as a stale placeholder and gets a real number (lesson L5). Re-running
never buys twice: Twilio is checked for a number already named
`Avansa <env> <business_id>` (`ENV` from the environment, so dev and prod,
which share the subaccount and the seeded ids, never adopt each other's
numbers) before buying, and Vapi for the number before importing.

**Per-business work:** if `vapi_assistant_id` is missing, the script first
runs `AgentConfigService.deploy_to_vapi()`, then buys the Twilio number,
imports it into Vapi linked to that assistant, and saves the three keys so
the dashboard picks it up immediately.

**No number available:** if the area code and everything within 50 miles of
the business phone are sold out, the business fails with "No local numbers
available" and nothing is bought. Pass a different `--area-code`.

---

## Programmatic system prompt updates

If you need to push a system prompt update outside the dashboard — for example, after editing `api/app/agents/config/templates/concierge.j2` directly — run:

```bash
cd api
make deploy-vapi
```

This calls `python scripts/deploy_vapi_assistant.py`, which PATCHes the business's Vapi assistant with the latest generated config.

**A prompt change isn't shipped until this runs.** Vapi keeps its own copy of each
assistant's prompt and tool schema; only web chat re-renders per request. So any edit
to `concierge.j2`, `render_system_prompt`, `render_vapi_assistant`, or a tool schema
leaves every phone line on the old prompt until it's redeployed — treat the redeploy
as part of the change, like running a migration. Push one business with
`uv run python scripts/deploy_vapi_assistant.py --business-id <id>` when only some are
stale, so an unrelated line doesn't change as a side effect.

To find which lines have drifted, fetch `GET https://api.vapi.ai/assistant/{id}` for
each business with a `settings_json.vapi_assistant_id` and diff
`model.messages[0].content` plus the tool names against
`await AgentConfigService().render_vapi_assistant(str(business_id), db)`.
`settings_json.vapi_deployed_at` only records when a push happened, not whether the
content still matches. Note that new prompt sections can make stale DB fields
load-bearing: adding the Contact section turned Mike's HVAC's 555 placeholder
`business_phone` into a number the agent would read out to callers, so check the
fields a new section renders before pushing.

---

## Allowed Assistants — what to set, and when

Avansa runs dev and prod against a **single Vapi workspace** with separate
API keys. That's simpler than running two workspaces, but a leaked dev key
could technically touch prod assistants since both live in the same
workspace.

### The cost of restriction — read this before tightening

Vapi private keys are **immutable after creation**. If you restrict
`Allowed Assistants` to a fixed ID list, every new assistant you create
later — every new onboarded business, every new vertical — requires:

1. Delete the existing key.
2. Recreate it with the expanded ID list (same name, same other settings).
3. Update `api/.env` (dev) or Railway `VAPI_API_KEY` (prod).
4. Restart `make dev` / wait for Railway auto-redeploy.

Since onboarding a business is the happy path of Avansa, this turns key
rotation into a routine operation rather than a security event. That cost
is usually not worth paying.

### Recommended defaults

| Key | Allowed Assistants | Why |
|---|---|---|
| `Avansa-Dev` | **empty** (no restriction) | Dev key lives in one `.env`. The only thing it can touch today is your own dev assistants — same workspace currently has no prod assistants. Restriction adds churn, gains little. |
| `Avansa-Prod` | **empty** until prod assistants exist separately from dev; **restrict to prod IDs only** once they do | Prod assistants are a smaller, slower-changing set, so restriction's ops cost is lower. But before restricting, see "When to move to two workspaces" below — it's often the better answer. |

### When to move to two Vapi workspaces

Once any of these is true, stop trying to police one workspace with key
restrictions and just split into `avansa-dev` and `avansa-prod` workspaces:

- You onboard your first paying customer (real PII / call audio in prod).
- You add or remove assistants more than once a month.
- A leak of either key would actually move the needle for the business.

With two workspaces, "all assistants" inside each workspace is exactly the
right scope — no `Allowed Assistants` gymnastics needed. **See "Splitting
dev and prod into two Vapi organizations" below for the runbook.**

### If you choose to restrict anyway

Sequence carefully — **deleting a key invalidates it instantly** and the
process using it (`make dev` or Railway service) will start 401-ing:

1. Confirm the dev assistant IDs — they're already in `api/.env` as
   `NEXT_PUBLIC_VAPI_ASSISTANT_HVAC`, `NEXT_PUBLIC_VAPI_ASSISTANT_MEDSPA`,
   `NEXT_PUBLIC_VAPI_ASSISTANT_LAW`, plus the `vapi_assistant_id` stored in
   each dev business's `settings_json`.
2. **For each prod business**, create a **separate prod assistant** in the
   Vapi dashboard. Quickest path: duplicate the matching dev assistant in
   the Vapi UI, rename with a `prod-` prefix, copy the new ID.
3. Update each prod business's `settings_json.vapi_assistant_id` in the
   prod DB to the new prod assistant ID.
4. Re-push the rendered config to Vapi against prod:

   ```bash
   DATABASE_URL='<prod-supabase-uri>' VAPI_API_KEY='<avansa-prod-key>' \
     WEBHOOK_URL='https://api.avansa.ai' \
     make deploy-vapi
   ```

5. In Vapi → API Keys, restrict each key. **Vapi private keys are immutable
   after creation** — there is no edit button, only reveal/copy/delete. To
   change Allowed Assistants on an existing key you must delete and
   recreate. Sequence:
   - Stop the process that uses the key (`make dev` for `Avansa-Dev`).
   - Delete the existing key (trash icon).
   - **+ Add Key** with the same name, the same Allowed Origins / Transient
     Assistant settings as before, and **Allowed Assistants** now set to the
     desired ID set (dev IDs for `Avansa-Dev`, prod IDs for `Avansa-Prod`).
   - Reveal/copy the new key → paste it back into the matching env
     (`api/.env` line for dev, Railway `VAPI_API_KEY` variable for prod).
   - Restart the process (`make dev`) or wait for Railway's auto-redeploy.

Until step 2 is done, **don't set Allowed Assistants on `Avansa-Prod`** —
restricting to dev IDs would leave the prod key with no usable assistants.
You can tighten **`Avansa-Dev` immediately** once the dev IDs are known,
which is the bigger win anyway (dev keys live on laptops; prod keys live
in Railway's secret store).

---

## Splitting dev and prod into two Vapi organizations

Cleanest long-term setup: one Vapi org for dev (`avansa-dev`), one for prod
(`avansa-prod`). A leaked dev key can't touch prod resources; "all
assistants" inside each org is the right scope; no per-key Allowed
Assistants management.

**Best time to do this is before you have customer assistants** — migration
cost scales with the number of assistants to recreate. Three landing demos
and three seeded businesses is the minimum.

### Where each assistant ends up

| Assistant | Org after split |
|---|---|
| Landing-page demos: `hvac-mikes`, `medspa-glow`, `law-smith-partners` (configs in `vapi/*.json`, IDs in `NEXT_PUBLIC_VAPI_ASSISTANT_*`) | **avansa-prod** (live on `avansa.ai`) |
| Seeded prod businesses (Mike's HVAC, Vision Plus, NuMe Aesthetics) | **avansa-prod** |
| Local dev sandbox / experimental assistants | **avansa-dev** |

### Runbook

#### 1 — Create the prod organization in Vapi

1. Vapi dashboard → top-left org switcher → **+ New Organization**.
2. Name: `avansa-prod`. The existing org becomes `avansa-dev` (rename it for clarity).
3. Switch into `avansa-prod` (org switcher).
4. **API Keys** → create `Avansa-Prod` private key (settings per "Get your Vapi API key" above — Allowed Origins empty, Allowed Assistants empty, Transient Assistant OFF).
5. **API Keys → Public Keys** → copy the new public key — it's org-scoped, not key-scoped, so it's different from dev's.
6. **Mirror provider setup from dev.** Org-scoped things that don't carry over and will silently break step 2 if missing:
   - **Voice Library / 11labs voices.** The configs use `sarah`, `rachel`, `antoni`. `sarah` is in Vapi's default 11labs allowlist for every org; `rachel`/`antoni` typically aren't, so import them under **Voice Library → Add Voice**, or attach an ElevenLabs API key under **Provider Credentials**. (If skipped, step 2 fails with `Couldn't Find 11labs Voice`.)
   - **Anthropic / OpenAI credentials.** If the dev org has provider keys attached, repeat in prod. Vapi will fall back to its shared inference if none are set, but org-attached keys give you billing isolation and rate-limit headroom.
   - **Transcriber (Deepgram).** Same story — if dev has a Deepgram key, attach to prod for consistent billing.

#### 2 — Recreate the 3 landing-page demos in prod

The configs already live in `vapi/*.json`. There's a script that POSTs them and prints the new IDs in env-var-paste format:

```bash
cd api
VAPI_API_KEY='<avansa-prod private key>' make create-demo-assistants
```

Output is paste-ready:

```
NEXT_PUBLIC_VAPI_ASSISTANT_HVAC=<new-id>
NEXT_PUBLIC_VAPI_ASSISTANT_MEDSPA=<new-id>
NEXT_PUBLIC_VAPI_ASSISTANT_LAW=<new-id>
```

The script dedupes by `name` — re-running is safe; already-created
assistants are kept. Pass `--force` only if you intentionally want
duplicates.

Update **Vercel → landing project → Environment Variables** with these
three values plus `NEXT_PUBLIC_VAPI_PUBLIC_KEY` (from step 1, item 5).
Redeploy the landing project.

#### 3 — Recreate the 3 prod business assistants

These are generated from each business's DB row, not from a static JSON, so
the path is `deploy_vapi_assistant.py` against the prod DB with the
`--include-uncreated` flag (so it'll POST/create for businesses that don't
yet have a `vapi_assistant_id`):

```bash
cd api
DATABASE_URL='<prod-supabase-uri>' \
  VAPI_API_KEY='<avansa-prod private key>' \
  WEBHOOK_URL='https://api.avansa.ai' \
  make deploy-vapi-bootstrap
```

For each business, the script POSTs a new assistant, captures the returned
`id`, and persists it back to `businesses.settings_json.vapi_assistant_id`
in the prod DB. Subsequent re-runs of plain `make deploy-vapi` (no
`-bootstrap`) will then PATCH the same assistant with config updates.

> **Single-quote `DATABASE_URL`** for the same reason as Step 1c in
> `PRODUCTION_SETUP.md` — Supabase passwords can contain `$` / backticks.

#### 4 — Point Railway and Vercel at the prod org

- **Railway → API service → Variables**: set `VAPI_API_KEY` to the new `Avansa-Prod` private key. Saving triggers an auto-redeploy. Verify with a smoke call.
- **Vercel → landing project → Environment Variables**: confirm the four `NEXT_PUBLIC_VAPI_*` values from steps 1 & 2 are saved. Redeploy.
- **Vercel → app project**: if the dashboard references any `NEXT_PUBLIC_VAPI_*` IDs, update those too.

#### 5 — Optionally clean up the dev org

The dev org now has the original 3 landing-demo assistants and 3 dev
business assistants that no longer match anything live. Two options:

- **Keep them** as a dev-only playground for prompt tuning. Useful — these
  are the ones you safely iterate on with `make deploy-vapi` against the
  local DB.
- **Delete them** in the Vapi UI if you'd rather start dev clean. The dev
  DB's `vapi_assistant_id` rows will then get re-created on the next
  `make deploy-vapi-bootstrap` against local DB.

### Verifying the split

```bash
# Prod
curl -H "Authorization: Bearer <avansa-prod key>" https://api.vapi.ai/assistant \
  | jq '.[].name'
# Should list the 3 landing demos + 3 prod business assistants. Nothing else.

# Dev
curl -H "Authorization: Bearer <avansa-dev key>" https://api.vapi.ai/assistant \
  | jq '.[].name'
# Should list only the dev-org assistants. The prod ones are invisible —
# different org, different scope.
```

Once verified, the dev key cannot see or touch prod assistants, full stop.
That's the actual isolation Allowed Assistants was trying to approximate.

---

## Webhook authentication (production)

In dev mode (`ENV=dev`) the webhook is unauthenticated — the validator
short-circuits in `api/app/api/v1/vapi.py::_verify_vapi_signature` so local
ngrok tunnels work without ceremony. In any other env the validator rejects
unsigned requests outright.

**Prod uses an org-level Custom Credential**, not a per-assistant
`server.secret`. One credential, one rotation point, all assistants
inherit it — and the `agent_config_service` renderer deliberately omits
`server.secret` so there's a single source of truth.

### Step 1 — Generate a fresh secret

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
```

Treat the output as canonical. The **same value** goes into Vapi and
into Railway's `VAPI_WEBHOOK_SECRET` env var. Anything you paste into
chat, screenshots, or tickets is compromised — regenerate.

### Step 2 — Create the credential in Vapi

The right primitive is buried — these clicks aren't obvious.

1. **Settings → Organization → General → Server URL** must be filled in
   first or Vapi silently rejects the Authorization save below. Use the
   full webhook path (not the bare host):

   ```
   https://api.avansa.ai/api/v1/vapi/webhook
   ```

   This is a fallback — our per-assistant `server.url` overrides it, so
   org-level only fires for assistants we haven't deployed. Set it
   anyway so the form validates.

2. **Settings → Organization → General → Authorization → Create
   Credential** drops you into **Settings → Integrations → Custom
   Credentials**. Scroll **all the way down** past every voice / model /
   transcriber / cloud provider tile to the **Server Configuration**
   category. Click the single tile there ("Configure custom server
   credentials and authentication").

3. In the **New Custom Credential** form:
   - **Authentication Type:** **Bearer Token** (switch from the OAuth 2.0 default).
   - **Credential Name:** `avansa-webhook-auth`.
   - **Token:** the value from Step 1.
   - **Header Name:** leave as `Authorization`, Bearer prefix ON. The
     validator (`api/app/api/v1/vapi.py:202-205`) only strips a literal
     `Bearer ` prefix (case-insensitive) from the `Authorization` header
     — if a future Vapi tweak emits the token without the prefix or under
     a different header name, the constant-time compare silently fails
     and every webhook 401s. If you change either field here, update the
     validator to match.
   - **Save.**

4. Return to **Settings → Organization → General → Authorization** and
   pick `avansa-webhook-auth` from the **Credential** dropdown. **Save.**
   Reload the page and confirm both the Server URL and the credential
   still display — if either reverts to placeholder, the form's
   validation silently dropped your changes (Server URL field is the
   usual culprit).

### Step 3 — Mirror the secret into Railway

```
VAPI_WEBHOOK_SECRET=<same value from Step 1>
```

Saving triggers a redeploy. No assistant redeploy is needed — the secret
isn't rendered into the assistant config.

### What the validator actually accepts

`_verify_vapi_signature` is permissive on the **transport** so the
operator can pick whichever Vapi UI primitive is most convenient, but
strict on the **value** (constant-time compare against
`VAPI_WEBHOOK_SECRET`). Three accepted shapes:

| Header | When Vapi sends it | Path |
|---|---|---|
| `Authorization: Bearer <secret>` | Org-level Custom Credential with Bearer Token type (the **current recommended setup**) | Path A — shared-secret match |
| `X-Vapi-Secret: <secret>` | Org-level "HTTP Headers" panel (legacy UI, still functional) | Path A — shared-secret match |
| `X-Vapi-Signature: sha256=<hex>` | Per-assistant `server.secret` in the assistant JSON | Path B — HMAC over body |

We keep Path B alive so any assistant deployed before the org-level
switch (with `server.secret` still set) doesn't 401 after a redeploy.
New assistants don't carry `server.secret`.

### Mismatch symptoms

If `VAPI_WEBHOOK_SECRET` in Railway doesn't match what's bound in the
Vapi org-level Authorization:

- Every call connects, the greeting plays, then the assistant says
  something like "I'm having trouble" and hangs up.
- Railway logs show `Invalid signature` 401s on `POST /api/v1/vapi/webhook`
  at exactly the call timestamps.
- The dashboard shows **zero** new `conversations` / `messages` /
  `leads` rows for that call — the tool-call dispatch never runs.

Two queries against prod DB confirm in 10 seconds:

```sql
SELECT business_id, channel, status, external_thread_id, created_at
FROM conversations
WHERE created_at > now() - interval '5 minutes';

SELECT l.business_id, c.name, c.phone, l.source, l.created_at
FROM leads l LEFT JOIN customers c ON c.id = l.customer_id
WHERE l.created_at > now() - interval '5 minutes';
```

Empty results + 401s in logs = secret mismatch. Both populated = working.

### Be careful with inline comments after `VAPI_WEBHOOK_SECRET=`

`pydantic-settings` (via python-dotenv) only strips a trailing `# comment`
when a space separates it from the value. The two cases that bite:

- **No space before `#`:** `FOO=hello# comment` parses to
  `"hello# comment"` — the comment becomes part of the secret and every
  request 401s.
- **Empty value with whitespace then `#`:** `FOO=   # comment` parses to
  `"# comment"`. The var is **non-empty**, so a guard like
  `if not settings.vapi_webhook_secret:` passes, and the validator
  constant-time-compares against the comment string.

Safest rule: put the comment on the line **above** and leave the value
line bare.

```env
# Used by api/app/api/v1/vapi.py to verify Vapi webhook auth.
VAPI_WEBHOOK_SECRET=<your-secret>
```

---

## Troubleshooting

| Symptom | Likely cause | Fix |
|---------|-------------|-----|
| AI answers but no lead appears in DB | `WEBHOOK_URL` not set or ngrok not running | Start ngrok, update `WEBHOOK_URL`, restart API |
| Tool call returns "Business not found" | `business_id` missing from Vapi assistant metadata | Push config via dashboard Save or `make deploy-vapi` |
| "Unknown tool" in logs | Tool name mismatch | Verify tool names in `render_vapi_assistant` match handler in `vapi.py` |
| No available slots offered | DB not seeded or no availability set | Run `make seed`; check Availability tab in Settings |
| 401 on webhook | Signature mismatch in non-dev env | Set `VAPI_WEBHOOK_SECRET` to match Vapi dashboard |
| Phone number not provisioning: 409 "No local numbers available" | Area code and everything nearby sold out in Twilio | Pass a different area code |
| Phone number not provisioning: 400 "…not configured" | `TWILIO_ACCOUNT_SID` / `TWILIO_AUTH_TOKEN` / `VAPI_API_KEY` unset | Set the Front Office subaccount's Twilio creds (PRODUCTION_SETUP.md) |
| Phone number not provisioning: 502 "Twilio error …" / "Vapi error …" | Provider refused (balance, suspended account, bad creds) | Read the error body; check Twilio Console → Billing or Vapi dashboard. Retrying is safe — it never buys twice |
| Calls to a business number stopped after a Twilio token rotation | Vapi still holds the old auth token on each imported number | Update each Vapi phone number with the new token |
