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
| Project URL | Settings → API → **Project URL** | `SUPABASE_URL` (api) + `NEXT_PUBLIC_SUPABASE_URL` (web) |
| Publishable key | Settings → API → API Keys → **publishable** (`sb_publishable_…`) | `NEXT_PUBLIC_SUPABASE_ANON_KEY` (web only — backend doesn't need it) |
| Secret key | Settings → API → API Keys → **secret** (`sb_secret_…`) | `SUPABASE_SERVICE_ROLE_KEY` (api only — never expose to browser) |
| DB connection string | Top of any project page → **Connect** → Direct tab → Session pooler | `DATABASE_URL` |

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

### 1e. Create Auth Users

The seed inserts two `users` rows that need matching Supabase auth users:

**A. Demo owner (Mike's HVAC)** — used by the "Try the demo" button on the
login page so a16z partners (or anyone) can click straight into a fully
populated dashboard.

1. Supabase dashboard → **Authentication** → **Users** → **Add user** →
   **Create new user**
2. Email: `mike@mikeshvac.example.com`
3. Password: `avansa-demo-2026` (or override via `NEXT_PUBLIC_DEMO_PASSWORD`)
4. **Auto Confirm User**: ON (skip email verification)
5. Copy the new user's UUID (visible after creation)
6. Set `DEMO_OWNER_AUTH_PROVIDER_ID=<that UUID>` in `.env` and re-run
   `make seed` so the seeded user row links to this Supabase identity.

**B. Platform admin (you)**:

1. Same flow → email `david@avansa.ai`, your own password.
2. Copy the UUID → set `ADMIN_AUTH_PROVIDER_ID=<UUID>` → re-run `make seed`.

> The first login will also work without setting these vars — `app/core/auth.py`
> falls back to looking up the `users` row by email and writes
> `auth_provider_id` on first sign-in. But pre-setting it via env makes the
> first request faster (one DB hit fewer) and is the recommended path for
> prod.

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
NEXT_PUBLIC_API_BASE_URL=https://api.avansa.ai
NEXT_PUBLIC_SUPABASE_URL=<from step 1b>
NEXT_PUBLIC_SUPABASE_ANON_KEY=<from step 1b>
# Optional: override the demo button defaults if you used different creds
NEXT_PUBLIC_DEMO_EMAIL=mike@mikeshvac.example.com
NEXT_PUBLIC_DEMO_PASSWORD=avansa-demo-2026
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

The dashboard ships with a built-in login flow:

- `web/app/app/login/page.tsx` — email + password sign in, plus a **Try the
  demo (Mike's HVAC)** button that pre-fills `NEXT_PUBLIC_DEMO_EMAIL` /
  `NEXT_PUBLIC_DEMO_PASSWORD` and submits.
- `web/app/middleware.ts` — redirects unauthenticated requests for any app
  route to `/login`, and bounces authenticated requests on `/login` to
  `/overview`. Skips static assets, `/api`, and `/widget` (public).
- `web/app/lib/api.ts` + `lib/server-api.ts` — both pull the Supabase
  session JWT and send it as `Authorization: Bearer <jwt>`.
- `web/app/components/nav/sidebar.tsx` — Sign out button at the bottom.

Backend behavior:

- In `ENV=prod`, every request must carry a valid Supabase JWT — the
  dev-auth fallback is disabled (`api/app/core/auth.py:get_current_user`).
- The JWT decoder accepts two shapes:
  1. **Fast path** — if the JWT contains custom claims `business_id` and
     `role` (set via a Supabase Auth Hook), use them directly.
  2. **Fallback** — otherwise, look up the `users` row by
     `auth_provider_id` (or by email on first login, then back-fill the
     UUID). Adds one DB round-trip per request.
- The fallback is the default. Adding a Supabase Auth Hook to inject custom
  claims is an optional perf optimization for later. See **Optional: Custom
  Claims Auth Hook** below.

### Optional: Custom Claims Auth Hook (perf, not required)

To eliminate the per-request DB lookup, configure a Supabase Auth Hook that
injects `business_id` and `role` into every JWT. In the Supabase SQL editor:

```sql
create or replace function public.add_business_claims(event jsonb)
returns jsonb
language plpgsql
as $$
declare
  u record;
  claims jsonb;
begin
  claims := event->'claims';
  select business_id, role, platform_admin
    into u
    from public.users
    where auth_provider_id = (event->>'user_id');

  if u.business_id is not null then
    claims := jsonb_set(claims, '{business_id}', to_jsonb(u.business_id::text));
    claims := jsonb_set(claims, '{role}', to_jsonb(u.role));
    claims := jsonb_set(claims, '{platform_admin}', to_jsonb(u.platform_admin));
  end if;

  return jsonb_set(event, '{claims}', claims);
end;
$$;
```

Then enable it in **Authentication → Hooks → Custom Access Token** and
select this function. New JWTs will carry the claims; the auth path
short-circuits the DB lookup. Existing sessions keep working via fallback.

---

## Step 6 — Verify End-to-End

```bash
# API health
curl https://api.avansa.ai/healthz

# Dashboard
open https://app.avansa.ai

# Three things to confirm:
#  1. Visiting / or /overview without a session → redirects to /login
#  2. Click "Try the demo (Mike's HVAC)" → lands at /overview, KPIs populate
#  3. Sign out (sidebar) → returns to /login; direct visits to /overview
#     redirect back to /login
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
