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

1. Log in to [app.vapi.ai](https://app.vapi.ai)
2. Click your account name (top right) → **API Keys**
3. Copy the **Private key**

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
