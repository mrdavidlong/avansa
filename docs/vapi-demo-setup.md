# Vapi Demo Setup — End-to-End Call → Lead → Booking

This guide walks you through getting a live Vapi phone call to create a real lead and booking that appear in the dashboard.

---

## Architecture

```
Call (206) 828 9680
       │
       ▼
Vapi assistant fc80b135  ──tool-calls──▶  POST /api/v1/vapi/webhook
       │                                        │
       │                                        ▼
       │                                  run_vapi_tool_call
       │                                  (create_lead, get_availability,
       │                                   create_booking)
       │                                        │
       │                                        ▼
       │                                  Postgres DB
       │                                        │
       ▼                                        ▼
 end-of-call-report  ────────────────▶  /leads  &  /bookings pages
```

The phone number is already wired to assistant `fc80b135-76d8-4ac1-930a-aee2a38f1ac1`. The assistant system prompt already instructs the LLM to call the tools. We just need to expose the backend and push the tool schemas.

---

## One-Time Setup

### 1. Install ngrok (if not already)

```bash
brew install ngrok/ngrok/ngrok
```

Sign in at https://ngrok.com and authenticate:
```bash
ngrok config add-authtoken <your-token>
```

### 2. Add env vars to `api/.env`

```env
VAPI_API_KEY=<your Vapi API key>
VAPI_WEBHOOK_URL=https://<your-ngrok-subdomain>.ngrok.io
```

**Where to find your Vapi API key:**
- Vapi dashboard → Account (top right) → API Keys → copy the private key

**VAPI_WEBHOOK_URL:** You'll fill this in after starting ngrok (step 4 below).

### 3. Seed the database

```bash
cd api
make seed
```

This creates Mike's HVAC with two providers (Mike Patterson, Carlos Reyes), five services, and Mon–Fri 8am–6pm availability.

---

## Running the Demo

### Step 1 — Start the API

```bash
cd api
make dev
```

Runs on `http://localhost:8000`.

### Step 2 — Start ngrok

In a separate terminal:
```bash
ngrok http 8000
```

Copy the `https://` URL it gives you (e.g. `https://abc123.ngrok.io`).

### Step 3 — Update VAPI_WEBHOOK_URL and deploy

Edit `api/.env`:
```env
VAPI_WEBHOOK_URL=https://abc123.ngrok.io
```

Then push the updated config (tools + serverUrl) to Vapi:
```bash
cd api
python scripts/deploy_vapi_assistant.py
```

This PATCHes assistant `fc80b135` with the tool schemas and your ngrok URL. You only need to re-run this whenever your ngrok URL changes or you update the agent config.

### Step 4 — Start the dashboard

```bash
cd web/app
pnpm dev
```

Open `http://localhost:3000` in your browser.

### Step 5 — Place a test call

Call **(206) 828 9680**. The AI receptionist will:
1. Greet you as Mike's HVAC
2. Ask about your service need
3. Collect your name, phone, address, urgency
4. Call `create_lead` → lead saved to DB
5. Call `get_availability` → real slots from DB
6. You pick a slot
7. Call `create_booking` → booking saved to DB

### Step 6 — Check the dashboard

- `http://localhost:3000/app/leads` → new lead with source `vapi_inbound`
- `http://localhost:3000/app/bookings` → new booking with status `scheduled`

---

## Vapi Dashboard Checks

Go to **app.vapi.ai** and verify the following on assistant `fc80b135` ("Avansa — Mike's HVAC"):

| Setting | Expected value |
|---------|----------------|
| Server URL | `https://<your-ngrok>.ngrok.io/api/v1/vapi/webhook` |
| Server messages | includes `tool-calls` |
| Metadata | `{"business_id": "22222222-2222-2222-2222-222222222222", ...}` |
| Model tools | 5 function definitions (create_lead, get_availability, etc.) |
| Phone number | (206) 828 9680 |

The deploy script sets all of these automatically.

---

## Getting a Webhook Secret (optional, for production)

In dev mode (`ENV=dev`) the webhook signature is not verified, so you don't need `VAPI_WEBHOOK_SECRET` for local testing.

For staging/prod:
1. Vapi dashboard → assistant `fc80b135` → Server → set a **Webhook Secret**
2. Copy that secret into your `.env`:
   ```env
   VAPI_WEBHOOK_SECRET=<secret from Vapi>
   ```

---

## Troubleshooting

| Symptom | Likely cause | Fix |
|---------|-------------|-----|
| AI answers but no lead in DB | `serverUrl` not set or ngrok not running | Re-run `deploy_vapi_assistant.py` with updated URL |
| Tool call returns "Business not found" | `business_id` missing from Vapi metadata | Check deploy script ran successfully |
| "Unknown tool" error in logs | Tool name mismatch | Verify tool names in `render_vapi_assistant` match handler in `vapi.py` |
| No available slots | DB not seeded | Run `make seed` |
| 401 on webhook | Signature mismatch in non-dev env | Set `VAPI_WEBHOOK_SECRET` to match Vapi dashboard |

---

## Re-deploying After Config Changes

Any time you change the system prompt (`concierge.j2`), service catalog, or tone settings, re-run:

```bash
cd api
python scripts/deploy_vapi_assistant.py
```

No dashboard changes needed — the script PATCHes Vapi automatically.
