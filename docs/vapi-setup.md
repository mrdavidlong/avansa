# Vapi Setup — Voice AI for Avansa Businesses

This guide explains how Vapi voice calling works in Avansa and how to configure it for local development or a new business.

---

## How it works

```
Incoming call
      │
      ▼
Vapi phone number (provisioned per business)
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

- A [Vapi](https://vapi.ai) account with a private API key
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
   - Vapi provisions a real phone number linked to the assistant
   - The number appears in Settings once provisioned

Any time you save Concierge Agent settings while the voice agent is enabled, the updated config is pushed to Vapi automatically. No manual deploy step needed.

---

## Programmatic system prompt updates

If you need to push a system prompt update outside the dashboard — for example, after editing `api/app/agents/config/templates/concierge.j2` directly — run:

```bash
cd api
make deploy-vapi
```

This calls `python scripts/deploy_vapi_assistant.py`, which PATCHes the business's Vapi assistant with the latest generated config.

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

## Webhook secret (production)

In dev mode (`ENV=dev`) the webhook signature is not verified. For staging or production:

1. In the Vapi dashboard, open the assistant → **Server** → set a **Webhook Secret**
2. Copy that secret into your `.env`:
   ```env
   VAPI_WEBHOOK_SECRET=<secret from Vapi dashboard>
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
| Phone number not provisioning | Vapi account balance or plan limit | Check Vapi dashboard → Billing |
