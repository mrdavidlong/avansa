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

The redesigned Supabase dashboard split the old combined "Settings → API"
page into **Settings → API Keys** (the keys) and **Integrations → Data
API** (PostgREST config — leave disabled, see `docs/SUPABASE_SETUP.md` for
why). JWT signing keys live at **Settings → JWT Keys**; new projects come
on ES256 by default, no env var needed.

| Setting | Where to find it | Env var name |
|---------|-----------------|--------------|
| Project URL | Has no page of its own anymore. Build it as `https://<ref>.supabase.co` — `<ref>` is your **Reference ID** at **Settings → General**, or read it off the dashboard URL (`.../project/<ref>/...`), or grab it from the **Connect** panel at the top of any page. | `SUPABASE_URL` (api) + `NEXT_PUBLIC_SUPABASE_URL` (web) |
| Publishable key | **Settings → API Keys** (`sb_publishable_…`) | `NEXT_PUBLIC_SUPABASE_ANON_KEY` (web only — backend doesn't need it) |
| Secret key | **Settings → API Keys** → Secret keys → **Reveal** (`sb_secret_…`) | `SUPABASE_SERVICE_ROLE_KEY` (api only — never expose to browser) |
| DB connection string | **Connect** (top of any page) → Direct tab → **Connection Method: Session pooler** → Type: URI | `DATABASE_URL` |

> The `DATABASE_URL` you'll copy looks like:
> `postgresql://postgres.<ref>:<password>@aws-<N>-us-west-2.pooler.supabase.com:5432/postgres`
>
> Two adjustments before using it:
> 1. **Swap the scheme** `postgresql://` → `postgresql+asyncpg://` — Avansa uses async SQLAlchemy.
> 2. **Host prefix varies per project** (`aws-0-`, `aws-1-`, …). Copy the host exactly from the Connect panel; don't assume `aws-0`.
>
> **Use Session pooler, not Transaction pooler.** Transaction pooler drops
> prepared statements between transactions and breaks SQLAlchemy/Alembic.
> Don't use Direct connection either — it's IPv6-only and most hosts can't
> reach it.

### 1c. Run Migrations

In your local terminal:

```bash
cd api
DATABASE_URL='<supabase-uri>' make migrate
```

> **Use single quotes** around `DATABASE_URL`. Supabase-generated passwords
> can contain `$`, `!`, or backticks; double quotes would let the shell
> expand them and silently mangle the password — producing a confusing
> auth error at connect time. Single quotes preserve every character
> literally.

### 1d. Seed Demo Data

Pass the four `*_AUTH_PROVIDER_ID` UUIDs from Step 1e so the seeded `users`
rows link to their Supabase auth identities up front. (Skipping these works
too — `app/core/auth.py` back-fills the link on first sign-in via email
match — but pre-setting them shaves a DB write off the first request.)

```bash
DATABASE_URL='<supabase-uri>' \
  OPENAI_API_KEY='<prod-key>' \
  DEMO_OWNER_AUTH_PROVIDER_ID='<biz1-uuid>' \
  DEMO_OWNER2_AUTH_PROVIDER_ID='<biz2-uuid>' \
  DEMO_OWNER3_AUTH_PROVIDER_ID='<biz3-uuid>' \
  ADMIN_AUTH_PROVIDER_ID='<david-uuid>' \
  make seed
```

> Takes ~60s — the knowledge-base content is embedded via the OpenAI
> embeddings API on the way in. Idempotent (upsert by primary key), so
> safe to re-run.

> **This command lands in shell history with the DB password and OpenAI
> key.** Prefix the line with a space if zsh's `HIST_IGNORE_SPACE` is set,
> or delete the entry from `~/.zsh_history` afterward. Belt-and-suspenders
> — those secrets also live in Railway / your password manager.

### 1e. Create Auth Users

The seed inserts **four** `users` rows (3 demo owners + 1 platform admin)
that each need a matching Supabase auth user in the prod project. Source of
truth is `api/scripts/seed.py` — the emails below are the seed defaults.

For each row in the table:

1. Supabase dashboard → **Authentication** → **Users** → **Add user** →
   **Create new user**.
2. Fill in email + password.
3. **Auto Confirm User**: **ON** (skip email verification).
4. Click **Create user**, then open the new row and copy its **User UID**.
5. Stash each UUID against the matching env var — you'll pass them all to
   `make seed` in Step 1d.

| # | Email | Password | env var | Lands you in |
|---|---|---|---|---|
| A | `avansa.biz1@gmail.com` | `avansa-demo-2026` | `DEMO_OWNER_AUTH_PROVIDER_ID` | Mike's HVAC |
| B | `avansa.biz2@gmail.com` | `avansa-demo-2026` | `DEMO_OWNER2_AUTH_PROVIDER_ID` | Vision Plus |
| C | `avansa.biz3@gmail.com` | `avansa-demo-2026` | `DEMO_OWNER3_AUTH_PROVIDER_ID` | NuMe Aesthetics |
| D | `david@avansa.ai` | your strong password | `ADMIN_AUTH_PROVIDER_ID` | Platform admin (`platform_admin=True`, switches tenants via `X-Avansa-Acting-Business-Id`) |

> **Why real Gmail addresses?** Avansa sends email notifications
> (missed-call summaries, invites, daily digests). A `*.example.com` inbox
> can't receive mail, so the demo would silently drop them — Gmail aliases
> let you verify delivery live during demos.

> The first login also works without pre-setting these env vars —
> `app/core/auth.py` falls back to looking up the `users` row by email and
> writes `auth_provider_id` on first sign-in. Pre-setting them via env saves
> that DB write and is the recommended prod path.

---

## Step 2 — Railway (API Server)

Railway is simpler than Fly.io for MVPs — deploy from GitHub, no CLI required.

### 2a. Create Account & Project

1. Go to [railway.app](https://railway.app) → **Login with GitHub**
2. **New Project** → **Deploy from GitHub repo** → select `avansa` (or the correct repo name)

### 2b. Configure the Service

The repo ships `api/Dockerfile` (uv + Python 3.12). Railway will build from
it and skip its own autodetection (Railpack's uv support on monorepos is
unreliable). Click the service → **Settings** tab:

- **Root Directory**: `api` — required. Without it, Railpack scans the repo
  root, finds only subdirectories, and refuses to build.
- **Build Command**: **leave blank.** The Dockerfile handles build steps.
- **Start Command**: **leave blank.** A Start Command set in the Railway UI
  overrides the Dockerfile's `CMD`; the `CMD` already runs uvicorn against
  `app.main:app` on `$PORT`.

> **Sanity check before the first deploy:** `git ls-files api/uv.lock`
> must return the file. Without it, the Docker build fails at
> `COPY pyproject.toml uv.lock ./`. (It's tracked here; the check just
> guards against future accidental ignore.)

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

- `web/app/app/login/page.tsx` — plain email + password sign-in form. Sign
  in with one of the seed-defined users from Step 1e (the prod demo creds
  are `avansa.biz1@gmail.com` / `avansa-demo-2026`).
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
#  2. Sign in as avansa.biz1@gmail.com / avansa-demo-2026 → lands at
#     /overview with Mike's HVAC KPIs populated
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
