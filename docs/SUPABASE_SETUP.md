# Supabase Setup — Step by Step

Practical, click-by-click guide for wiring Avansa to Supabase Auth. Aimed at
the case where Supabase has never been set up for this repo before.

The destination state, when this guide is done:

- Two Supabase projects exist: `avansa-dev` and `avansa-prod`.
- Local dev is wired to `avansa-dev`. Visiting `http://localhost:3000`
  redirects to `/login`; clicking **Try the demo (Mike's HVAC)** signs you
  in as the seeded owner and lands you on the dashboard.
- The seeded `users` table rows are linked to real Supabase auth users via
  `auth_provider_id`.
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

## Step 1 — Create the `avansa-dev` project

1. Go to [supabase.com](https://supabase.com) → **New project**.
2. Fill the form:

   | Field | Value | Notes |
   |---|---|---|
   | Organization | `David's Org (FREE)` | Or your default |
   | GitHub (optional) | **Skip** | Don't connect. Avansa uses Alembic for migrations; the Supabase GitHub integration would create a competing schema-management system. |
   | Project name | `avansa-dev` | |
   | Database password | Click **Generate a password** | Copy it to a password manager — you'll need it for `DATABASE_URL`. |
   | Region | Drill into **Americas** → pick **US West (Oregon)** or **US West (N. California)** | You're in Seattle; pick a nearby region for low latency. |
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

### From Settings → API

| Field | Use as env var |
|---|---|
| **Project URL** (e.g. `https://abc123.supabase.co`) | `SUPABASE_URL` + `NEXT_PUBLIC_SUPABASE_URL` |
| **Project API keys → anon public** (long `eyJ…` string) | `SUPABASE_ANON_KEY` + `NEXT_PUBLIC_SUPABASE_ANON_KEY` |
| **JWT Settings → JWT Secret** (click **Reveal**, short hex string) | `SUPABASE_JWT_SECRET` |

### From Settings → Database

Click **Connection string** → **URI** tab → choose **Session pooler** (port
5432). Copy the string. It looks like:

```
postgresql://postgres.<project-ref>:[YOUR-PASSWORD]@aws-0-us-west-2.pooler.supabase.com:5432/postgres
```

Replace `[YOUR-PASSWORD]` with the password from Step 1.

For the Avansa backend, swap the scheme from `postgresql://` to
`postgresql+asyncpg://`:

```
postgresql+asyncpg://postgres.<project-ref>:<password>@aws-0-us-west-2.pooler.supabase.com:5432/postgres
```

This goes into `DATABASE_URL`.

> **Why Session pooler, not Transaction pooler?** Alembic migrations and
> long-lived async connections need session-level state. Transaction pooler
> drops prepared statements between transactions and breaks SQLAlchemy.

---

## Step 3 — Fill local env files

You should **not** point local dev at the prod DB. For now, use Supabase for
**auth only** (JWT signing) and keep your existing local Postgres for data.

### `api/.env`

Edit the existing file. Set these:

```env
ENV=dev
DEBUG=true

# Keep your existing local Postgres for inner-loop dev:
DATABASE_URL=postgresql+asyncpg://<your-mac-username>@localhost:5432/avansa

# From Step 2 — Supabase API:
SUPABASE_URL=https://<project-ref>.supabase.co
SUPABASE_ANON_KEY=<long-eyJ-string>
SUPABASE_JWT_SECRET=<hex-string>

# Filled in Step 4 below — leave blank for now:
DEMO_OWNER_AUTH_PROVIDER_ID=
ADMIN_AUTH_PROVIDER_ID=
```

Leave the rest of `.env` as-is.

### `web/app/.env.local`

Create this file (Next.js reads it automatically; it is git-ignored). Note
the `NEXT_PUBLIC_` prefix — the values are exposed to the browser at build
time.

```env
NEXT_PUBLIC_API_BASE_URL=http://localhost:8000
NEXT_PUBLIC_SUPABASE_URL=https://<project-ref>.supabase.co
NEXT_PUBLIC_SUPABASE_ANON_KEY=<long-eyJ-string>

# Optional: override the "Try the demo" button defaults.
# Only set these if you used different credentials in Step 4.
# NEXT_PUBLIC_DEMO_EMAIL=mike@mikeshvac.example.com
# NEXT_PUBLIC_DEMO_PASSWORD=avansa-demo-2026
```

---

## Step 4 — Create Supabase auth users

The seed inserts two `users` rows that need matching Supabase auth identities
to log in via the new `/login` page.

### A. The demo owner (used by the "Try the demo" button)

1. Supabase dashboard → **Authentication** → **Users** → **Add user** →
   **Create new user**.
2. Email: `mike@mikeshvac.example.com`
3. Password: `avansa-demo-2026`
4. **Auto Confirm User**: **ON** (skip email verification).
5. Click **Create user**.
6. The new user appears in the list. Click it; its **User UID** is shown at
   the top of the detail panel — a UUID like
   `a1b2c3d4-e5f6-7890-abcd-ef1234567890`. Copy it.
7. Paste it into `api/.env`:

   ```env
   DEMO_OWNER_AUTH_PROVIDER_ID=a1b2c3d4-e5f6-7890-abcd-ef1234567890
   ```

### B. The platform admin (you)

1. Same flow → email `david@avansa.ai`, your own strong password,
   **Auto Confirm User: ON**.
2. Copy the User UID.
3. Paste into `api/.env`:

   ```env
   ADMIN_AUTH_PROVIDER_ID=<that-UUID>
   ```

> The admin user has `platform_admin=True` in the seed, so logging in as
> them unlocks `/admin/businesses` and the **X-Avansa-Acting-Business-Id**
> impersonation header.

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
2. Click **Try the demo (Mike's HVAC)** → after ~1 second you land on
   `/overview`. The KPI cards populate (70+ leads, 33 bookings, recovered
   revenue, etc.).
3. Open DevTools → **Network** tab → click any nav item. The request to
   `localhost:8000/api/v1/...` should carry an `Authorization: Bearer ey…`
   header. (Not `X-Avansa-Dev-Admin: 1` anymore.)
4. Click the **Sign out** button at the bottom of the left sidebar →
   returns to `/login`.
5. With the session cleared, manually visit `http://localhost:3000/overview`
   → should **redirect back to `/login`**.
6. On the login form, type a wrong password and click **Sign in** → an
   error message appears in red; you stay on `/login`.

If all six pass, the auth flow is working.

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

4. (Optional) Seed prod with Mike's HVAC for the a16z review URL. Same
   command, with prod `DATABASE_URL` and `OPENAI_API_KEY` (knowledge base
   embeddings take ~60s):

   ```bash
   DATABASE_URL="..." OPENAI_API_KEY="..." \
     DEMO_OWNER_AUTH_PROVIDER_ID="<prod-supabase-uid>" \
     ADMIN_AUTH_PROVIDER_ID="<prod-supabase-uid>" \
     make seed
   ```

5. Create the prod Supabase auth users (Step 4) **in the prod project**.
   UUIDs are different from dev — that's expected.
6. Configure Railway (API) and Vercel (frontend) env vars with the prod
   credentials. See `docs/PRODUCTION_SETUP.md` for the full deployment
   runbook.

---

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `/login` shows red error "Supabase is not configured" when you click **Try the demo** | `NEXT_PUBLIC_SUPABASE_URL` / `_ANON_KEY` missing from `web/app/.env.local`, OR Next.js dev server didn't reload after you added them | Stop `pnpm dev`, save `.env.local`, restart `pnpm dev`. The `NEXT_PUBLIC_*` vars are baked at build time / dev-server start. |
| `/login` accepts credentials, but API requests return 401 | `SUPABASE_JWT_SECRET` in `api/.env` doesn't match the Supabase project | Re-copy from **Settings → API → JWT Settings → JWT Secret** (click **Reveal**). Restart `make dev`. |
| API returns 401 with "Authenticated user has no business membership" | The Supabase user's UUID isn't in the local `users.auth_provider_id` column | Either: (a) re-run Step 5 (`make seed`) after setting `DEMO_OWNER_AUTH_PROVIDER_ID` in `api/.env`, or (b) sign in once — the email-fallback path back-fills the UUID automatically on first request. |
| Middleware redirect loop (`/login` → `/login` → …) | Browser cached an expired Supabase session cookie | DevTools → **Application** → **Cookies** → delete all `sb-*` cookies for `localhost:3000`. Refresh. |
| `Try the demo` button hangs on "Signing in…" | Wrong demo password — set `NEXT_PUBLIC_DEMO_PASSWORD` in `web/app/.env.local` to the password you set in Step 4 | Or fall back: reset the Supabase user's password to `avansa-demo-2026` via **Authentication → Users → ⋯ → Send password recovery** then set it from the email link. |
| `make seed` complains `column "auth_provider_id" of relation "users" does not exist` | DB hasn't been migrated to the latest schema | `make migrate`, then `make seed`. |
| Backend log shows `InvalidTokenError: Signature verification failed` | Frontend `NEXT_PUBLIC_SUPABASE_URL` points at a different Supabase project than the one whose JWT Secret is in `api/.env` | They must match — both should point at `avansa-dev`. Common mistake: mixed up dev and prod credentials. |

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

## Reference

- Implementation: `api/app/core/auth.py`, `web/app/lib/supabase.ts`,
  `web/app/middleware.ts`, `web/app/app/login/page.tsx`
- Tests: `api/tests/test_auth.py`
- Production runbook (Railway + Vercel + DNS): `docs/PRODUCTION_SETUP.md`
- Architecture overview: `docs/ARCHITECTURE.md` §1
