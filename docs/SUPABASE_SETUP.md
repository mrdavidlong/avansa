# Supabase Setup — Step by Step

Practical, click-by-click guide for wiring Avansa to Supabase Auth. Aimed at
the case where Supabase has never been set up for this repo before.

The destination state, when this guide is done:

- Two Supabase projects exist: `avansa-dev` and `avansa-prod`.
- Local dev is wired to `avansa-dev`. Visiting `http://localhost:3000`
  redirects to `/login`. Signing in with `avansa.biz1@gmail.com` lands you
  in Mike's HVAC; `avansa.biz2@gmail.com` lands you in Vision Plus.
- The seeded `users` table rows are linked to real Supabase auth users via
  `auth_provider_id`.
- Real Gmail addresses are used for the demo owners
  (`avansa.biz1@gmail.com`, `avansa.biz2@gmail.com`) so any future email
  notification can actually be delivered to a real inbox during demos.
- Backend tests (`make test`) and the auth-flow click-through both pass.

Estimated time: **30–45 minutes**.

---

## Prerequisites

- Supabase account (free tier is fine to start). Sign up at
  [supabase.com](https://supabase.com).
- Local Postgres already running for current dev (optional — you can switch
  to Supabase's DB directly, but it's slower for inner-loop dev).
- The repo cloned at `/Users/davidlong/code/avansa`.
- `api/.env` exists (copy from `.env.example` if not).

---

## How Avansa uses Supabase (mental model)

Supabase provides **two independent services** and Avansa uses them
independently — this is the most important thing to understand before
walking through the steps.

### 1. Authentication (the JWT)

Sign-in happens entirely between the browser and Supabase. Supabase issues
a signed JWT; the backend just *verifies* it. Verification is a pure
crypto operation against Supabase's **public key** — no shared secret, no
network call to Supabase per request (the public key is fetched once and
cached in-process).

```
Browser                  Avansa API              Supabase Auth
   │                         │                       │
   │── POST /auth/v1/token ───────────────────────►  │
   │                         │                       │
   │◄── JWT (signed ES256) ────────────────────────  │
   │                         │                       │
   │── GET /leads + Bearer ►│                       │
   │                         │── GET /.well-known/jwks.json ─►  (once per process,
   │                         │◄── public key ─────── │            then cached)
   │                         │                       │
   │                         │ verify signature ← pure crypto, no I/O
   │                         │ resolve business_id ← local DB lookup
   │                         │ SELECT * FROM leads WHERE business_id = ?
   │◄── 200 OK leads[] ─────│
```

### 2. Database (Postgres)

A regular Postgres database. **Avansa does not require Supabase's database
for local dev.** You run Postgres on your Mac for inner-loop speed; the
schema is managed by Alembic (same migrations work on either DB). You
only need Supabase Postgres when you deploy to prod.

### Why the two are decoupled

The JWT is verified by signature alone — the backend doesn't need to ask
Supabase "is this user real?" because the signature math already proves
it. That means: **you can use Supabase for auth while keeping data in
local Postgres**, which is the dev setup. The only DB hit during auth is
the local `users` table lookup to resolve `business_id` from
`auth_provider_id`.

### Local vs prod — what changes

|                              | Local dev                              | Production (deployed API)             |
|------------------------------|----------------------------------------|---------------------------------------|
| `DATABASE_URL`               | Local Postgres (`localhost:5432`)      | Supabase prod Postgres (Session pooler) |
| Supabase project             | `avansa-dev`                           | `avansa-prod` (separate project)      |
| `SUPABASE_URL`               | `https://<dev-ref>.supabase.co`        | `https://<prod-ref>.supabase.co`      |
| `NEXT_PUBLIC_SUPABASE_ANON_KEY` (web) | dev publishable key            | prod publishable key                  |
| `SUPABASE_SERVICE_ROLE_KEY` (api) | dev secret key                     | prod secret key                       |
| Demo users                   | Created in `avansa-dev`                | Created in `avansa-prod` (different UUIDs) |
| `users.auth_provider_id`     | Dev Supabase UUIDs                     | Prod Supabase UUIDs                   |
| Hosting                      | `make dev` + `pnpm dev`                | Railway/Fly/Render + Vercel           |
| Env vars set in              | `.env` files                           | Host's dashboard (never files)        |

**Two separate Supabase projects** so test users, schema experiments, and
password-reset emails never leak from dev into prod. Same reason you
wouldn't share a production database with dev.

### What the keys do

| Key | Format | Who uses it | Lives where |
|---|---|---|---|
| **Publishable key** | `sb_publishable_…` | Browser (via `supabase-js`) to call Supabase Auth | `NEXT_PUBLIC_SUPABASE_ANON_KEY` — shipped to client, safe |
| **Secret key** | `sb_secret_…` | Backend, to invite/create users via Supabase Admin API | `SUPABASE_SERVICE_ROLE_KEY` — **server-only**, never in browser |
| **JWT signing key** | ES256 keypair, lives in Supabase | Supabase signs tokens (private); backend verifies (public) | Public half fetched from JWKS; private half never leaves Supabase |
| **DB password** | random | Postgres connection string | `DATABASE_URL` only (prod), like any DB password |

---

## Step 1 — Create the `avansa-dev` project

1. Go to [supabase.com](https://supabase.com) → **New project**.
2. Fill the form:

   | Field | Value | Notes |
   |---|---|---|
   | Organization | `David's Org (FREE)` | Or your default |
   | GitHub (optional) | **Skip** | Don't connect. Avansa uses Alembic for migrations; the Supabase GitHub integration would create a competing schema-management system. |
   | Project name | `avansa-dev` | |
   | Database password | Click **Generate a password** | Copy it to a password manager — you'll need it for `DATABASE_URL`. |
   | Region | Drill into **Americas** → pick **US West (Oregon)** `us-west-2` | You're in Seattle; pick a nearby region for low latency. **Ignore the green "Recommended" badge** — it's a momentary latency probe from your current network and may point at a far region (e.g. Ohio); it can even flip between page loads. `us-west-2` is correct for a Seattle-based, US-West-hosted (Railway) setup, and matches `PRODUCTION_SETUP.md`. |
   | Security: Enable Data API | **Uncheck** | Avansa serves all data through FastAPI; PostgREST endpoints just add attack surface. |
   | Security: Automatically expose new tables | **Uncheck** | Moot if Data API is off; uncheck for clarity. |
   | Security: Enable automatic RLS | **Leave unchecked** | Avansa enforces tenant isolation in the API layer. Backend connects with a privileged role that bypasses RLS anyway. Revisit if you ever turn Data API back on. |
   | Postgres Type | **Postgres (DEFAULT)** | Don't use OrioleDB (alpha). |

3. Click **Create new project**. Wait ~2 min for provisioning.

> **Don't create `avansa-prod` yet.** Get dev working end-to-end first; then
> repeat this step for prod with the same settings.

---

## Step 2 — Collect credentials

In the Supabase dashboard for `avansa-dev`:

### Where these live in the dashboard

> **The old combined "Settings → API" page is gone.** The redesigned
> Supabase UI splits it into separate **Settings → API Keys** and
> **Settings → JWT Keys** pages, and moves PostgREST config to
> **Integrations → Data API**. Map of what you need:

| Field | Where in the new UI | Use as env var |
|---|---|---|
| **Project URL** (`https://<ref>.supabase.co`) | Has no page of its own now. Build it from your **Reference ID** (**Settings → General**), or read the `<ref>` straight off the browser address bar (`.../project/<ref>/...`), or open the **Connect** panel (top of any page). The **Integrations → Data API** page is intentionally blank because we disabled the Data API — that's expected; **don't enable it just to see the URL.** | `SUPABASE_URL` (api/.env) + `NEXT_PUBLIC_SUPABASE_URL` (web/app/.env.local) |
| **Publishable key** (`sb_publishable_…`) | **Settings → API Keys** | `NEXT_PUBLIC_SUPABASE_ANON_KEY` (web/app/.env.local only — backend doesn't need it) |
| **Secret key** (`sb_secret_…`, click **Reveal**) | **Settings → API Keys** → Secret keys | `SUPABASE_SERVICE_ROLE_KEY` (api/.env only — **never** ship to browser) |

> **No JWT secret env var.** Avansa verifies user JWTs against Supabase's
> asymmetric **JWT signing keys** (ES256). The backend fetches the public
> key from `<SUPABASE_URL>/auth/v1/.well-known/jwks.json` automatically and
> caches it in-process — no shared secret needed. Confirm your project is
> on signing keys at **Settings → JWT Keys**; the active key should be
> ECDSA P-256 (ES256). New projects get this by default. If you see only a
> "Legacy JWT Secret", click **Rotate to new signing key** first.

> **The secret API key is required** for the admin "Create business + invite
> owner" flow and the owner "Invite team member" flow — those endpoints
> use the Supabase admin REST API (`/auth/v1/admin/invite`) to send magic
> links. Without it, invites work in stub mode (user row created locally,
> no email sent, returns `via_stub: true`). Useful for local dev; required
> for prod.
> **Treat the secret key like a database password. Never expose to
> the browser.** Only `api/.env`, never `web/app/.env.local`. The legacy
> `service_role` `eyJ…` key still works too — the admin REST endpoints
> accept either format during the migration period — but new projects
> should use `sb_secret_…` for consistency.

### Database connection string (skip for local dev — see callout below)

> **You only need this for production**, not local dev. Per the mental
> model section above, local dev keeps `DATABASE_URL` pointed at your
> Mac's Postgres for inner-loop speed. Skip ahead to Step 3, fill in the
> Supabase URL + keys you already have, and come back here only when you
> reach Step 7 (prod deploy).

When you're ready: click the **Connect** button at the top of any project
page. (Supabase replaced the old **Settings → Database → Connection
string** page with this top-level panel.)

In the "Connect to your project" panel:

1. The panel lists **several** connection strings — Direct connection,
   Transaction pooler, and Session pooler (older layouts hide them behind
   tabs; newer ones show them as separate sections). They all reach the same
   database; only the routing differs.
2. Choose the **Session pooler** one. Identify it by host
   `…pooler.supabase.com`, port `5432`, user `postgres.<project-ref>`.
   - Do **not** use **Direct connection** (`db.<ref>.supabase.co`) — it's
     IPv6-only and many cloud hosts and home ISPs can't reach it.
   - Do **not** use **Transaction pooler** (port `6543`) — it drops prepared
     statements and breaks Alembic/async SQLAlchemy.
3. If there's a **Type** selector, leave it on `URI`.
4. Copy the string. It looks like:

   ```
   postgresql://postgres.<project-ref>:[YOUR-PASSWORD]@aws-0-us-west-2.pooler.supabase.com:5432/postgres
   ```

   > The host prefix varies per project — it may be `aws-0-`, `aws-1-`, or
   > another number depending on which pooler your project landed on. **Copy
   > the host exactly from the panel; don't assume `aws-0`.**

5. Replace `[YOUR-PASSWORD]` with the password from Step 1.
6. Swap the scheme `postgresql://` → `postgresql+asyncpg://` (Avansa uses
   async SQLAlchemy):

   ```
   postgresql+asyncpg://postgres.<project-ref>:<password>@aws-0-us-west-2.pooler.supabase.com:5432/postgres
   ```

That string is what goes into `DATABASE_URL` in your *prod* env (Railway,
Fly, etc. — set there as a real env var, not in a file).

> **Why Session pooler, not Transaction pooler?** Alembic migrations and
> long-lived async connections need session-level state. Transaction pooler
> drops prepared statements between transactions and breaks SQLAlchemy.

> **Why not Direct connection?** It uses IPv6, which many residential and
> cloud-host networks don't have. The Session pooler is IPv4-friendly and
> behaves the same way at the SQL layer for our use case.

---

## Step 3 — Fill local env files

You should **not** point local dev at any Supabase DB (dev or prod). Use
Supabase for **auth only** (JWT signing) and keep your existing local
Postgres for data. See the mental-model section for why this works — the
two services are independent.

### `api/.env`

Edit the existing file. Set these:

```env
ENV=dev
DEBUG=true

# Keep your existing local Postgres for inner-loop dev:
DATABASE_URL=postgresql+asyncpg://<your-mac-username>@localhost:5432/avansa

# From Step 2 — Supabase API:
SUPABASE_URL=https://<project-ref>.supabase.co
SUPABASE_SERVICE_ROLE_KEY=sb_secret_<...>

# Filled in Step 4 below — leave blank for now:
DEMO_OWNER_AUTH_PROVIDER_ID=         # avansa.biz1@gmail.com (Mike's HVAC)
DEMO_OWNER2_AUTH_PROVIDER_ID=        # avansa.biz2@gmail.com (Vision Plus)
ADMIN_AUTH_PROVIDER_ID=              # david@avansa.ai (platform admin)
```

> **No `SUPABASE_ANON_KEY` on the backend.** The publishable key is a
> frontend-only concern — it goes in `web/app/.env.local` as
> `NEXT_PUBLIC_SUPABASE_ANON_KEY` (next section). Likewise, if you had a
> `SUPABASE_JWT_SECRET` line, **delete it** — JWKS verification replaced
> it.

Leave the rest of `.env` as-is.

### `web/app/.env.local`

Copy `web/app/.env.example` to `web/app/.env.local` and fill in the
Supabase values. Next.js reads `.env.local` automatically; it is
git-ignored (see project-root `.gitignore`). The `NEXT_PUBLIC_` prefix
makes values available in the browser at build time.

```env
NEXT_PUBLIC_API_BASE_URL=http://localhost:8000
NEXT_PUBLIC_SUPABASE_URL=https://<project-ref>.supabase.co
NEXT_PUBLIC_SUPABASE_ANON_KEY=sb_publishable_<...>
```

> **Why `.env.local` instead of `.env`?** Next.js loads env files in this
> order, each overriding the last: `.env` → `.env.development` →
> `.env.local` → `.env.development.local`. `.env.local` is gitignored by
> default so per-developer Supabase keys never get committed. The backend
> uses `.env` (not `.env.local`) because pydantic-settings doesn't
> implement Next.js's layered model — different ecosystem convention.

---

## Step 4 — Create Supabase auth users

The seed inserts three `users` rows that need matching Supabase auth
identities so you can sign in. **Auto Confirm User: ON** for every one of
these — skip email verification.

For each user below:

1. Supabase dashboard → **Authentication** → **Users** → **Add user** →
   **Create new user**.
2. Fill in email + password from the table.
3. **Auto Confirm User**: **ON**.
4. Click **Create user**.
5. Click the new row; copy the **User UID** (UUID at the top of the
   detail panel, like `a1b2c3d4-e5f6-7890-abcd-ef1234567890`).
6. Paste it into the matching env var in `api/.env`.

| # | Email | Password | env var in `api/.env` | Lands you in |
|---|---|---|---|---|
| A | `avansa.biz1@gmail.com` | `avansa-test-2026` | `DEMO_OWNER_AUTH_PROVIDER_ID` | Mike's HVAC |
| B | `avansa.biz2@gmail.com` | `avansa-test-2026` | `DEMO_OWNER2_AUTH_PROVIDER_ID` | Vision Plus |
| C | `david@avansa.ai` | your strong password | `ADMIN_AUTH_PROVIDER_ID` | Platform admin (any tenant via switcher) |

> The admin user has `platform_admin=True` in the seed, so logging in as
> them unlocks `/admin/businesses` and the **X-Avansa-Acting-Business-Id**
> impersonation header.

> **Why real Gmail addresses for the demo owners?** Avansa will eventually
> send email notifications (missed-call summaries, invites, daily digests).
> A `*.example.com` address can't receive mail, so the demo would silently
> drop those notifications. Two Gmail aliases (or a `+1` / `+2` variant of
> a single inbox) lets us actually verify delivery during demos.

---

## Step 4b — Allow-list the invite / reset redirect URL

When an admin invites an owner (`/admin`) or a user clicks **Forgot
password?**, Supabase emails a link. After the invitee clicks it, Supabase
redirects them to the dashboard's **set-password** page
(`<FRONTEND_BASE_URL>/auth/set-password`), where they choose a password. The
backend passes that URL as `redirect_to` on the invite (see
`api/app/services/supabase_admin.py::invite_redirect_url`), but **Supabase
ignores any `redirect_to` not on its allow-list** — and silently falls back to
the Site URL, dropping the invitee on a dead-end sign-in page.

Add the path to the allow-list:

1. Supabase dashboard → **Authentication** → **URL Configuration**.
2. Under **Redirect URLs**, add:
   - Local: `http://localhost:3000/auth/set-password`
   - Prod: `https://frontoffice.avansa.ai/auth/set-password`
3. Save. (You can use a wildcard like `http://localhost:3000/**` for local dev.)

Set `FRONTEND_BASE_URL` in `api/.env` to the matching origin (defaults to
`http://localhost:3000`).

---

## Step 5 — Re-seed the local DB

This step takes your now-filled env vars and writes the Supabase UUIDs into
the local `users` table, linking seeded rows to Supabase identities.

```bash
cd /Users/davidlong/code/avansa/api
make seed
```

You should see no errors. The seed is idempotent (upsert by primary key), so
re-running is safe.

To verify the link was written:

```bash
psql avansa -c "select email, role, auth_provider_id from users;"
```

The `auth_provider_id` column should now show your Supabase UUIDs (not
`NULL`).

---

## Step 6 — Test the auth flow end-to-end

In two terminals:

```bash
# Terminal 1
cd /Users/davidlong/code/avansa/api
make dev    # uvicorn on :8000
```

```bash
# Terminal 2
cd /Users/davidlong/code/avansa/web/app
pnpm dev    # next on :3000
```

In a browser:

1. Visit `http://localhost:3000` → should **redirect to `/login`**. The
   navy-blue login screen appears.
2. Type `avansa.biz1@gmail.com` / `avansa-test-2026` → click **Sign in**
   → land on `/overview`. The Mike's HVAC KPI cards populate (70+ leads,
   33 bookings, recovered revenue, etc.).
3. Open DevTools → **Network** tab → click any nav item. The request to
   `localhost:8000/api/v1/...` should carry an `Authorization: Bearer ey…`
   header. (Not `X-Avansa-Dev-Admin: 1` anymore.)
4. Click the **Sign out** button at the bottom of the left sidebar →
   returns to `/login`.
5. Sign in as `avansa.biz2@gmail.com` / `avansa-test-2026` → land on
   `/overview` with **Vision Plus** data instead. Confirms tenant
   isolation: same UI, different business's data.
6. Sign out. With the session cleared, manually visit
   `http://localhost:3000/overview` → should **redirect back to `/login`**.
7. On the login form, type a wrong password and click **Sign in** → an
   error message appears in red; you stay on `/login`.

If all seven pass, the auth flow is working.

### Also run the automated suite

```bash
cd api && make test
```

The new `tests/test_auth.py` covers the four important paths (JWT with full
claims, DB lookup by `auth_provider_id`, email back-fill, no-membership 401)
plus signature/format errors. Expect 7 passes.

---

## Step 7 — Repeat for `avansa-prod`

Once dev works end-to-end, create the prod project:

1. Repeat **Step 1** with project name `avansa-prod`. Same settings.
2. Repeat **Step 2** to collect credentials. Save them in a password
   manager — they will not be checked into the repo.
3. Use the prod `DATABASE_URL` (Session pooler) for the prod API
   deployment. **Run migrations against it:**

   ```bash
   cd api
   DATABASE_URL="postgresql+asyncpg://postgres.<prod-ref>:<pw>@...:5432/postgres" make migrate
   ```

4. (Optional) Seed prod for the a16z review URL. Same command, with prod
   `DATABASE_URL` and `OPENAI_API_KEY` (knowledge base embeddings take
   ~60s):

   ```bash
   DATABASE_URL="..." OPENAI_API_KEY="..." \
     DEMO_OWNER_AUTH_PROVIDER_ID="<prod-supabase-uid-for-biz1>" \
     DEMO_OWNER2_AUTH_PROVIDER_ID="<prod-supabase-uid-for-biz2>" \
     ADMIN_AUTH_PROVIDER_ID="<prod-supabase-uid-for-david>" \
     make seed
   ```

5. Create the prod Supabase auth users (Step 4 — all three) **in the prod
   project**. UUIDs are different from dev — that's expected.
6. Configure Railway (API) and Vercel (frontend) env vars with the prod
   credentials. See `docs/PRODUCTION_SETUP.md` for the full deployment
   runbook.

---

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `/login` shows red error "Supabase is not configured" when you click **Sign in** | `NEXT_PUBLIC_SUPABASE_URL` / `_ANON_KEY` missing from `web/app/.env.local`, OR Next.js dev server didn't reload after you added them | Stop `pnpm dev`, save `.env.local`, restart `pnpm dev`. The `NEXT_PUBLIC_*` vars are baked at build time / dev-server start. |
| `/login` accepts credentials, but API requests return 401 | Backend can't verify the token's signature — usually `SUPABASE_URL` mismatch (points at a different project than the frontend) | Confirm `SUPABASE_URL` in `api/.env` matches `NEXT_PUBLIC_SUPABASE_URL` in `web/app/.env.local`. Restart `make dev` (JWKS client is built once per process). |
| API requests return 503 "JWKS fetch failed" | Backend can't reach `<SUPABASE_URL>/auth/v1/.well-known/jwks.json` (network blocked, project paused, or URL typo) | `curl https://<project-ref>.supabase.co/auth/v1/.well-known/jwks.json` — should return JSON with a `keys` array. If it 404s, your `SUPABASE_URL` is wrong. |
| API requests return 401 "Invalid auth token: The algorithm 'ES256' is not in the algorithms whitelist" or similar | Your Supabase project is still on the legacy HS256 JWT Secret (not migrated to Signing Keys yet) | **Authentication → JWT Signing Keys → Rotate to new signing key**. Old sessions stay valid until they refresh. |
| API returns 401 with "Authenticated user has no business membership" | The Supabase user's UUID isn't in the local `users.auth_provider_id` column | Either: (a) re-run Step 5 (`make seed`) after setting `DEMO_OWNER_AUTH_PROVIDER_ID` in `api/.env`, or (b) sign in once — the email-fallback path back-fills the UUID automatically on first request. |
| Middleware redirect loop (`/login` → `/login` → …) | Browser cached an expired Supabase session cookie | DevTools → **Application** → **Cookies** → delete all `sb-*` cookies for `localhost:3000`. Refresh. |
| Sign in returns `{"code":"invalid_credentials", ...}` | The Supabase user for that email doesn't exist, or password doesn't match what you set in Step 4 | Confirm via **Authentication → Users** the email exists and is **Confirmed**. To reset password: **⋯ → Send password recovery** and follow the email link. |
| Inviting a user returns `API 502 … {"error_code":"over_email_send_rate_limit","msg":"email rate limit exceeded"}` | Supabase's **built-in** email service is hard-capped at **2 emails/hour** project-wide (the limit field on **Authentication → Rate Limits** is greyed out and can't be raised) | Short term: wait ~1h for the limit to reset. Real fix: configure **custom SMTP** (Step 9) — that unlocks the email rate-limit field and removes the 2/h ceiling. |
| Re-inviting an email that "already has an account" | The Supabase auth identity for that email still exists (removing a user deletes only the local `users` row, not the shared Supabase identity), so an *invite* can't be re-issued | Expected — the app re-creates the membership and **best-effort sends a password-reset email** so they can set a new password. It no longer 502s if that email can't go out; instead the UI says "couldn't email a reset — they sign in with their existing password (or use Forgot password)." If the invitee is **unconfirmed** (never accepted the original invite) and the reset email doesn't arrive, delete the user under **Authentication → Users** and invite again for a fresh invite email. |
| Invited user is a member of two businesses but only sees one | Each business is a separate `users` row; one identity can belong to several | The sidebar **business switcher** now appears for any user with more than one membership — switch from there. (Previously only platform admins could switch, so the second membership looked invisible.) |
| `make seed` complains `column "auth_provider_id" of relation "users" does not exist` | DB hasn't been migrated to the latest schema | `make migrate`, then `make seed`. |
| Backend log shows `InvalidTokenError: Signature verification failed` | Frontend `NEXT_PUBLIC_SUPABASE_URL` points at a different Supabase project than the backend's `SUPABASE_URL` (so JWKS public key doesn't match the signing key) | They must match — both should point at `avansa-dev`. Common mistake: mixed up dev and prod credentials. |

---

## (Optional) Step 8 — Custom Claims Auth Hook

For perf: by default, every authenticated request hits the DB to resolve
`business_id` / `role` from `users.auth_provider_id`. Configure a Supabase
Auth Hook to inject these as JWT claims and skip the lookup.

In Supabase SQL editor (**SQL Editor → New query**):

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

Then **Authentication → Hooks → Custom Access Token** → enable, select
`add_business_claims`. New JWTs carry the claims; the auth fast path takes
over (no DB hit). Existing sessions keep working via the fallback until they
refresh.

This is a "ship it now, optimize later" decision — the DB-lookup fallback is
fine for V1 and pilots. Add the hook when you start seeing real load.

---

## Step 9 — Custom SMTP for invite / reset emails (Resend)

**Required for production. Recommended for dev once you start testing invites in
bulk.**

Supabase's **built-in** email service is meant only for early development: it's
hard-capped at **2 emails/hour** project-wide, and that limit on
**Authentication → Rate Limits** is greyed out — you can't raise it. The moment
you test invites or password resets more than a couple of times an hour you hit
`over_email_send_rate_limit` (see Troubleshooting). Configuring **custom SMTP**
removes the cap (you set your own limit) and is the only supported way to send
auth emails in production.

[Resend](https://resend.com) is the quickest to wire up (generous free tier,
SMTP relay, good deliverability). Any provider works — SendGrid, Postmark, AWS
SES — the SMTP fields are identical.

### 9.1 — Create a Resend account + sender

1. Sign up at [resend.com](https://resend.com).
2. **Domains → Add Domain** → enter your sending domain (e.g. `avansa.ai`).
   Add the DNS records Resend shows (SPF/`MX` + DKIM `TXT` records) at your DNS
   provider, then click **Verify**. Verification typically takes a few minutes.
   - For a quick dev smoke test before DNS is ready, you can send from Resend's
     shared `onboarding@resend.dev` sender, but switch to your own verified
     domain before relying on it.
3. **API Keys → Create API Key** (name it e.g. `supabase-smtp`, scope: *Sending
   access*). Copy the key — `re_...`. You won't see it again.

### 9.2 — Enable custom SMTP in Supabase

In the project (do this in **both** `avansa-dev` and `avansa-prod` when you set
up prod): **Authentication → Emails → SMTP Settings → Enable Custom SMTP**, then:

| Field | Value |
|---|---|
| Host | `smtp.resend.com` |
| Port | `465` (implicit TLS) — or `587` for STARTTLS |
| Username | `resend` |
| Password | your Resend API key (`re_...`) |
| Sender email | e.g. `no-reply@avansa.ai` (must be on the verified domain) |
| Sender name | `Avansa` |

Click **Save**.

### 9.3 — Raise the email rate limit

With custom SMTP enabled, **Authentication → Rate Limits → "Rate limit for
sending emails"** becomes editable. Bump it to a sane value (e.g. `30–100`
emails/hour for pilots). Resend's own plan limits still apply on top.

### 9.4 — Verify

1. From `/admin`, invite a fresh email address (one with no existing Supabase
   identity). Within a few seconds the "You've been invited" email should arrive
   from your Resend sender (not `noreply@mail.app.supabase.io`).
2. Click the link → lands on `/auth/set-password` (Step 4b). Set a password →
   `/overview`.
3. Check the **Resend dashboard → Emails** log to confirm the send and
   delivery status.

> Sender domain alignment matters for deliverability: the **Sender email**
> domain in Supabase must match the domain you verified in Resend, or messages
> land in spam / get rejected.

---

## Reference

- Implementation: `api/app/core/auth.py`, `web/app/lib/supabase.ts`,
  `web/app/lib/require-auth.ts` (per-page auth gate; replaced the
  Edge middleware after a Next.js 14.2 `__dirname` polyfill crash —
  see the require-auth file header for the full reasoning),
  `web/app/app/login/page.tsx`, `web/app/app/login/login-form.tsx`
- Tests: `api/tests/test_auth.py`
- Invite / reset redirect: `api/app/services/supabase_admin.py`
  (`invite_redirect_url`), `web/app/app/auth/set-password/page.tsx` (Step 4b)
- Custom SMTP for auth emails: Step 9 above
- Production runbook (Railway + Vercel + DNS): `docs/PRODUCTION_SETUP.md`
- Architecture overview: `docs/ARCHITECTURE.md` §1
