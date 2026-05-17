# Production Setup Guide

Step-by-step instructions for deploying Avansa to production.
Target stack: **Supabase** (Postgres + Auth) · **Railway** (API) · **Vercel** (Dashboard).

---

## Prerequisites

- GitHub repo pushed (Railway and Vercel both deploy from GitHub)
- Domain: `avansa.ai` (landing already deployed here via Vercel)
- OpenAI API key (`OPENAI_API_KEY`)
- Vapi keys (`VAPI_API_KEY`, assistant IDs)

---

## Step 1 — Supabase (Database + Auth)

### 1a. Create Project

1. Go to [supabase.com](https://supabase.com) → **New project**
2. Name: `avansa-prod`, Region: **US West (us-west-2)**, set a strong database password
3. Wait ~2 min for provisioning

### 1b. Collect Credentials

From the Supabase dashboard:

| Setting | Where to find it | Env var name |
|---------|-----------------|--------------|
| Project URL | Settings → API → **Project URL** | `SUPABASE_URL` |
| Anon/public key | Settings → API → **anon public** | `SUPABASE_ANON_KEY` |
| Service role key | Settings → API → **service_role** | `SUPABASE_SERVICE_ROLE_KEY` |
| DB connection string | Settings → Database → **URI** (use the "Session mode" URI) | `DATABASE_URL` |

> The `DATABASE_URL` looks like:  
> `postgresql://postgres.[ref]:[password]@aws-0-us-west-2.pooler.supabase.com:5432/postgres`

### 1c. Run Migrations

In your local terminal (with `.env` pointing at Supabase):

```bash
cd api
DATABASE_URL="<supabase-uri>" make migrate
```

### 1d. Seed Demo Data

```bash
DATABASE_URL="<supabase-uri>" OPENAI_API_KEY="<your-key>" make seed
```

> This embeds the knowledge base content — takes ~60s with OpenAI API.

### 1e. Create Demo User

1. Supabase dashboard → **Authentication** → **Users** → **Invite user**
2. Email: `david@avansa.ai` (or your email)
3. Set a password in the confirmation email
4. Note: the seed creates `david@avansa.ai` in the `users` table with `platform_admin=True`.
   After login, Supabase will populate `auth_provider_id` automatically on first sign-in.

---

## Step 2 — Railway (API Server)

Railway is simpler than Fly.io for MVPs — deploy from GitHub, no CLI required.

### 2a. Create Account & Project

1. Go to [railway.app](https://railway.app) → **Login with GitHub**
2. **New Project** → **Deploy from GitHub repo** → select `avansa` (or the correct repo name)

### 2b. Configure the Service

1. Railway auto-detects Python. It will use the `Dockerfile` if present, otherwise Nixpacks.
2. Click the service → **Settings** tab:
   - **Root Directory**: `api`
   - **Build Command**: `uv sync` (or leave blank if Railway detects it)
   - **Start Command**: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`

### 2c. Set Environment Variables

In the **Variables** tab, add:

```
DATABASE_URL=<supabase-uri>
SUPABASE_URL=<from step 1b>
SUPABASE_ANON_KEY=<from step 1b>
SUPABASE_SERVICE_ROLE_KEY=<from step 1b>
OPENAI_API_KEY=<your-key>
ANTHROPIC_API_KEY=<your-key>
LLM_PROVIDER=openai
ENV=prod
SECRET_KEY=<generate with: python -c "import secrets; print(secrets.token_hex(32))">
VAPI_API_KEY=<your-vapi-key>
```

Optional (for Google Calendar sync):
```
GOOGLE_CLIENT_ID=<from GCP console>
GOOGLE_CLIENT_SECRET=<from GCP console>
```

### 2d. Get Your Railway URL

1. **Settings** → **Networking** → **Generate Domain**
2. Note the URL: e.g. `avansa-api-production.up.railway.app`
3. Test: `curl https://avansa-api-production.up.railway.app/healthz`

### 2e. Custom Domain (optional)

1. **Settings** → **Networking** → **Custom Domain** → enter `api.avansa.ai`
2. Railway shows a CNAME target — add it to DNS (Step 4 below)

---

## Step 3 — Vercel (Dashboard)

### 3a. Create Project

1. [vercel.com](https://vercel.com) → **Add New Project** → import `avansa` repo
2. **Root Directory**: `web/app`
3. **Framework**: Next.js (auto-detected)
4. Click **Deploy** (first deploy will fail — env vars missing, fix in next step)

### 3b. Set Environment Variables

In Vercel project → **Settings** → **Environment Variables**:

```
NEXT_PUBLIC_API_URL=https://api.avansa.ai
NEXT_PUBLIC_SUPABASE_URL=<from step 1b>
NEXT_PUBLIC_SUPABASE_ANON_KEY=<from step 1b>
```

Then **Redeploy** (Deployments tab → ⋯ → Redeploy).

### 3c. Add Custom Domain

1. **Settings** → **Domains** → **Add domain** → `app.avansa.ai`
2. Vercel shows a CNAME target — add it to DNS (Step 4 below)

---

## Step 4 — DNS

Go to wherever `avansa.ai` DNS is managed (likely your Vercel project for the root domain, or Namecheap/Cloudflare if you manage DNS separately).

Add two CNAME records:

| Host | Type | Value |
|------|------|-------|
| `api` | CNAME | Railway domain (e.g. `avansa-api-production.up.railway.app`) |
| `app` | CNAME | `cname.vercel-dns.com` |

TTL: 300 seconds. Propagation: 5–15 minutes.

---

## Step 5 — Login Page (Dashboard Auth)

The dashboard (`web/app`) needs a login page that uses Supabase Auth. This is built as part of the codebase at `/app/login/page.tsx`. It uses:

- `@supabase/supabase-js` — already a common Next.js pattern
- `NEXT_PUBLIC_SUPABASE_URL` and `NEXT_PUBLIC_SUPABASE_ANON_KEY` env vars
- On success → redirects to `/app` (the dashboard)

In `ENV=prod`, the API dev-auth fallback is disabled — every request must carry a valid Supabase JWT.

---

## Step 6 — Verify End-to-End

```bash
# API health
curl https://api.avansa.ai/healthz

# Dashboard
open https://app.avansa.ai

# Login with: david@avansa.ai + password set in Step 1e
# Should redirect to dashboard showing demo businesses
```

---

## Troubleshooting

| Problem | Likely cause | Fix |
|---------|-------------|-----|
| API returns 500 on first request | Missing env var | Check Railway logs: **Deployments** → **View logs** |
| Supabase connection refused | Wrong DATABASE_URL format | Use the "Session mode" URI, not "Transaction mode" |
| Login redirects in loop | NEXT_PUBLIC_SUPABASE_* not set | Redeploy after adding vars |
| Knowledge indexing fails | OPENAI_API_KEY missing on Railway | Add to Railway env vars |
| Google Calendar not working | OAuth redirect URI mismatch | Add `https://api.avansa.ai/api/v1/integrations/google/callback` to GCP OAuth allowed URIs |

---

## Estimated Manual Time

| Step | Time |
|------|------|
| Supabase project + credentials | 5 min |
| Run migrations + seed | 5 min |
| Create demo user | 2 min |
| Railway setup + env vars | 10 min |
| Vercel setup + env vars | 8 min |
| DNS records | 5 min |
| Verify + troubleshoot | 10 min |
| **Total** | **~45 min** |
