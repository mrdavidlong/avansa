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
| Publishable key | **Settings → API Keys** (`sb_publishable_…`) | `NEXT_PUBLIC_SUPABASE_ANON_KEY` (web only — backend doesn't need it). It's public by design; tables are protected by migration `07156adef03f` (row-level security on, no public-role grants), see OPERATIONS.md §6. |
| Secret key | **Settings → API Keys** → Secret keys → **Reveal** (`sb_secret_…`) | `SUPABASE_SERVICE_ROLE_KEY` (api only — never expose to browser) |
| DB connection string | **Connect** (top of any page) → the **Session pooler** connection string | `DATABASE_URL` |

> **The Connect modal shows several connection strings — pick the right one.**
> It lists Direct connection, Transaction pooler, and Session pooler (older
> layouts hide them behind tabs; newer ones show them as separate sections).
> They all point at the same database; only the routing differs. Use **Session
> pooler**. Tell them apart by the host and user:
>
> | Option | Host | Port | User | Use it? |
> |--------|------|------|------|---------|
> | **Session pooler** | `…pooler.supabase.com` | `5432` | `postgres.<ref>` | ✅ **this one** |
> | Transaction pooler | `…pooler.supabase.com` | `6543` | `postgres.<ref>` | ❌ drops prepared statements → breaks SQLAlchemy/Alembic |
> | Direct connection | `db.<ref>.supabase.co` | `5432` | `postgres` | ❌ IPv6-only; most laptops/Railway can't reach it |
>
> The Session pooler `DATABASE_URL` looks like:
> `postgresql://postgres.<ref>:<password>@aws-<N>-us-west-2.pooler.supabase.com:5432/postgres`
>
> Two adjustments before using it:
> 1. **Swap the scheme** `postgresql://` → `postgresql+asyncpg://` — Avansa uses async SQLAlchemy.
> 2. **Host prefix varies per project** (`aws-0-`, `aws-1-`, …). Copy the host exactly from the Connect panel; don't assume `aws-0`.
>
> Note the Session pooler **username is `postgres.<ref>`** (the project ref is
> appended), not plain `postgres` — easy to miss if you hand-edit the string.

### 1c. Run Migrations

**As of 2026-09-27, this runs automatically on every deploy** — set in the
Railway dashboard at **Settings → Deploy → Pre-deploy Command** =
`uv run alembic upgrade head`. Runs before the new container starts serving,
for any deploy trigger (a push to `main` or a manual "Deploy" click). You
should not need to do this by hand for a routine schema change; if you don't
see it running, check the deploy's logs for the pre-deploy step (a brief
`Starting Container` → alembic lines → `Stopping Container`, *before* the
real app container builds) before falling back to the manual path below.

This is a plain dashboard setting, not a config file — Railway's Config as
Code (`railway.json`) was tried first and looked right, but never actually
took effect for this service (confirmed via the resolved deploy config
showing no pre-deploy step at all), most likely because the service had
never opted into Config as Code before Railway closed new opt-ins on
2026-08-28. Don't reintroduce a `railway.json` here expecting it to work.

**Health check (set 2026-10-27):** the same dashboard page has
**Settings → Deploy → Healthcheck Path** = `/healthz` (timeout left at the
300 s default). Railway keeps the old deploy serving until the new one
answers `/healthz` with 200, so deploys and variable changes don't drop
traffic. Without it, the API returned 502 for up to a minute on every deploy
(BACKLOG #39).

**Manual / break-glass — `make migrate-prod`.** Still the right tool for the
very first migration on a brand-new environment (before the Railway service
exists at all), or to apply a migration out-of-band without waiting on a
deploy. Save the prod connection string once in `api/.env.prod` (gitignored,
so the secret is never committed) and you won't have to hunt for it again:

```bash
cd api
cp .env.prod.example .env.prod      # then paste the real Session-pooler URI into it
make migrate-prod                   # applies `alembic upgrade head` to prod
```

It's the same `alembic upgrade head`, just pointed at prod, and is a no-op
when already at head — safe to re-run any time you're unsure.

**One-off alternative** (no `.env.prod` file):

```bash
cd api
DATABASE_URL='<supabase-uri>' make migrate
```

> **Use single quotes** around `DATABASE_URL`. Supabase-generated passwords
> can contain `$`, `!`, or backticks; double quotes would let the shell
> expand them and silently mangle the password — producing a confusing
> auth error at connect time. Single quotes preserve every character
> literally. (`.env.prod` already single-quotes it for you.)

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
| A | `avansa.biz1@gmail.com` | `avansa-test-2026` | `DEMO_OWNER_AUTH_PROVIDER_ID` | Mike's HVAC |
| B | `avansa.biz2@gmail.com` | `avansa-test-2026` | `DEMO_OWNER2_AUTH_PROVIDER_ID` | Vision Plus |
| C | `avansa.biz3@gmail.com` | `avansa-test-2026` | `DEMO_OWNER3_AUTH_PROVIDER_ID` | NuMe Aesthetics |
| D | `david@avansa.ai` | your strong password | `ADMIN_AUTH_PROVIDER_ID` | Platform admin (`platform_admin=True`, switches tenants via `X-Avansa-Acting-Business-Id`) |

> **Why real Gmail addresses?** Avansa sends email notifications
> (missed-call summaries, invites, daily digests). A `*.example.com` inbox
> can't receive mail, so the demo would silently drop them — Gmail aliases
> let you verify delivery live during demos.

> The first login also works without pre-setting these env vars —
> `app/core/auth.py` falls back to looking up the `users` row by email and
> writes `auth_provider_id` on first sign-in. Pre-setting them via env saves
> that DB write and is the recommended prod path.

### 1f. (Optional) Point a GUI at the prod DB

For poking at prod from TablePlus / Postico / pgAdmin / SQLTools, see
[README.md → Viewing your data (GUI) → Prod](../README.md#viewing-your-data-gui).
Same `DATABASE_URL` you used for migrations, split across the tool's
connection fields.

---

## Step 2 — Railway (API Server)

Railway is simpler than Fly.io for MVPs — deploy from GitHub, no CLI required.

### 2a. Create Account & Project

1. Go to [railway.app](https://railway.app) → **Login with GitHub**
2. **New Project** → **Deploy from GitHub repo** → select `avansa` (or the correct repo name)

### 2b. Configure the Service

The repo ships `api/Dockerfile` (uv + Python 3.12 — note local venvs are on
3.14, so the container runs one minor behind dev). Railway will build from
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

#### First — clear Railway's "Suggested Variables" panel

When you open the **Variables** tab for the first time, Railway scans the
repo's `.env.example` and pre-fills a "Suggested Variables" section. **Don't
just click Add on these** — most of the suggested values are dev defaults
that will break prod (`ENV=dev`, `DATABASE_URL` pointing at localhost,
`CORS_ORIGINS` pointing at localhost, etc.), and several of the suggested
vars don't belong on Railway at all (seed-only, frontend-only, or unused).

**Dismiss every suggested row** (click the X on each) and add the prod set
manually using the lists below. Use the **Raw Editor** toggle in the top-
right of the Variables tab to paste many at once.

#### REQUIRED — API won't work in prod without these

| Var | Value | Why |
|---|---|---|
| `ENV` | `prod` | **Critical.** In any non-prod value, `api/app/core/auth.py` falls back to returning a hardcoded user for unauthenticated requests — bypassing JWT verification entirely. `prod` enforces it. |
| `DEBUG` | `false` | Tracebacks in responses + verbose logs. Don't ship `true`. |
| `CORS_ORIGINS` | `https://business.avansa.ai` | Comma-separated allowed origins. Must include the frontend domain or browser blocks every API call. |
| `DATABASE_URL` | `postgresql+asyncpg://postgres.<ref>:<pw>@aws-<N>-us-west-2.pooler.supabase.com:5432/postgres` | Prod Supabase URI. Paste raw — Railway handles quoting. Use the **rotated** password if you reset it after Step 1c. |
| `SUPABASE_URL` | `https://<ref>.supabase.co` | Used to fetch the JWKS public key for JWT verification (`/auth/v1/.well-known/jwks.json`). |
| `SUPABASE_SERVICE_ROLE_KEY` | `sb_secret_…` from Supabase **Settings → API Keys → Secret keys → Reveal** | Used by admin/invite flows. Without it, invites silently stub instead of sending email. |
| `OPENAI_API_KEY` | `sk-…` from the **avansa-prod** OpenAI service-account key (see `docs/LLM_KEYS_SETUP.md` for how to create dev/prod keys cleanly) | LangGraph agent + knowledge-base embeddings. |
| `LLM_PROVIDER` | `openai` | Selects the agent's provider. `anthropic` is the alternative. |
| `CHAT_LLM_PROVIDER` | `anthropic` (since 2026-12-14) | Overrides `LLM_PROVIDER` for web chat only, so web chat can run on Claude while the phone stays on OpenAI. Needs `ANTHROPIC_API_KEY`, and `ANTHROPIC_CHAT_MODEL` set to `claude-haiku-5-5` or removed. To put web chat back on gpt-4o, remove this variable. |
| `WEBHOOK_URL` | `https://api.avansa.ai` | Callback base URL for Vapi tool calls + Google Calendar push notifications. **No trailing slash.** Must match your custom domain in Step 2e (or temporarily use the Railway-assigned `*.up.railway.app` URL until DNS is live). |

#### CONDITIONALLY REQUIRED — only if you use that feature

| Var | When to set | Value source |
|---|---|---|
| `VAPI_API_KEY`, `VAPI_WEBHOOK_SECRET`, `VAPI_PHONE_NUMBER` | Voice features | **Recommended:** run dev and prod in two separate Vapi **organizations** (`avansa-dev` and `avansa-prod`) — full isolation, no Allowed Assistants management, and the cheapest time to set up is **before** you have customer assistants. See `docs/vapi-setup.md` → "Splitting dev and prod into two Vapi organizations" for the runbook (creates the prod org, recreates the 3 landing demos via `make create-demo-assistants`, recreates the 3 prod business assistants via `make deploy-vapi-bootstrap`). `VAPI_API_KEY` is then the prod org's `Avansa-Prod` private key. Phone number in E.164 (`+1…`). |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | Calendar sync | GCP project `avansa-ai-prod` → Google Auth Platform → Clients (see [Rotating server secrets](#rotating-server-secrets)) |
| `GOOGLE_REDIRECT_URI` | Calendar sync | `https://api.avansa.ai/api/v1/integrations/google/callback` — must match the URI whitelisted in GCP |
| `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM_NUMBER` | Business AI phone lines + SMS | The **Avansa Front Office** Twilio subaccount (not the main Avansa account): switch to it in the Twilio Console and copy its Account SID and auth token. It holds every business's AI line (bought by `provision-phone` and imported into Vapi) and the shared toll-free texting number. See ARCHITECTURE.md §9 "Business phone numbers live in Twilio" for why. Vapi stores this auth token on each imported number, so if you rotate it, update every Vapi phone number with the new token too or inbound calls stop. |

##### `VAPI_WEBHOOK_SECRET` — the one most likely to silently break voice

The Vapi-vars row above lumps `VAPI_WEBHOOK_SECRET` in with the others,
but it's the var most likely to cause a subtle prod outage and deserves
its own callout.

**Generate it once:**

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
```

Paste the **same** value into:
1. Railway → API service → Variables → `VAPI_WEBHOOK_SECRET`.
2. Vapi dashboard → Settings → Integrations → Custom Credentials →
   Server Configuration → Bearer Token. Bind that credential from
   Settings → Organization → General → Authorization.

Full step-by-step in [docs/vapi-setup.md → Webhook authentication](vapi-setup.md#webhook-authentication-production)
— including the non-obvious "Server URL field must be filled in or the
Authorization save silently no-ops" trap.

**Mismatch symptoms** (the value on Railway doesn't match what's bound
in Vapi):
- Calls connect; the assistant says the greeting then hangs up with
  some variant of "I'm having trouble".
- Railway logs show `Invalid signature` 401s on `POST /api/v1/vapi/webhook`.
- Zero new `conversations`, `messages`, or `leads` rows in the prod DB
  for the affected call timestamps.

If any of those three signals fire, regenerate, paste into **both**
places, and dial again — don't try to debug other layers first.

> Be careful with inline comments after `VAPI_WEBHOOK_SECRET=`.
> `pydantic-settings` (via python-dotenv) strips a `# comment` only when
> a space separates it from the value — `FOO=hello # comment` parses to
> `"hello"`. Two cases bite:
>
> - **No space before `#`:** `FOO=hello# comment` → `"hello# comment"`.
> - **Empty value with whitespace then `#`:** `FOO=   # comment` →
>   `"# comment"` (the var is **non-empty**, so any check like
>   `if not settings.vapi_webhook_secret:` passes and every webhook 401s
>   against the comment text).
>
> Safest rule: put the comment on the line **above** and leave the value
> line bare.

#### OPTIONAL — sensible to set, nothing breaks without them

| Var | Value | Why |
|---|---|---|
| `LOG_TO_FILE` | `false` | Railway containers are ephemeral; files vanish on redeploy. Just log to stdout (Railway captures it). |
| `LOG_LEVEL` | `INFO` | Code default; explicit is clearer. |
| `OPENAI_CHAT_MODEL` | `gpt-4o` | Code default. Used by the **chat agent** (LangGraph ReAct in the dashboard widget) — multi-step tool routing where reasoning depth matters and 600ms latency is invisible. |
| `OPENAI_VOICE_MODEL` | `gpt-4o-mini` | Code default. Used by **voice assistants** (Vapi-rendered per business) — first-token latency on phone calls is felt by the caller on every turn; mini is ~210ms faster than 4o, ~4× cheaper, and quality drop is invisible on short structured intake turns. Independent from `OPENAI_CHAT_MODEL` since voice and chat have opposite latency-vs-reasoning tradeoffs. |
| `OPENAI_BACKGROUND_MODEL` | `gpt-4o-mini` | Code default. Used by **conversation sentiment scoring** (`app/agents/sentiment.py`), which runs off the conversation on a dashboard page load. Nobody is waiting on it mid-call and it returns a few structured fields, so cost per call dominates — not reasoning depth (chat) or first-token latency (voice). Same value as `OPENAI_VOICE_MODEL` today but a **separate knob on purpose**: retuning voice to a premium low-latency model must not silently raise the cost of scoring every conversation. |
| `ANTHROPIC_API_KEY`, `ANTHROPIC_CHAT_MODEL`, `ANTHROPIC_VOICE_MODEL`, `ANTHROPIC_BACKGROUND_MODEL` | the key and the chat model: yes, web chat runs on them; the other two only if the phone or background work moves | See `docs/LLM_KEYS_SETUP.md` for the workspace-based setup pattern. Same three-surface split as the OpenAI vars — defaults are `claude-haiku-5-5` for chat, `claude-haiku-4-5-20251001` for voice and background. |
| `LANGCHAIN_TRACING_V2=true`, `LANGCHAIN_API_KEY=lsv2_…`, `LANGCHAIN_PROJECT=avansa-prod` | LangSmith tracing | **Leave unset for now.** Prod traces would send customer chats to LangSmith, which the privacy policy (§4) doesn't list yet. Steps to turn it on: BACKLOG Group A #9. |
| `FOLLOWUP_DISPATCHER_ENABLED`, `FOLLOWUP_DISPATCHER_INTERVAL_SECONDS` | code defaults (`true`, `60`) | Only set if changing |

#### ⛔ DO NOT SET — noise in the Suggested panel

These will appear as suggestions because they're in `.env.example`, but
they don't belong on Railway:

- **`DEMO_OWNER_EMAIL`, `DEMO_OWNER_AUTH_PROVIDER_ID`, `DEMO_OWNER2_*`,
  `DEMO_OWNER3_*`, `ADMIN_EMAIL`, `ADMIN_AUTH_PROVIDER_ID`** — read only by
  `api/scripts/seed.py`, which runs locally against prod DB (Step 1d).
  Setting them on Railway does nothing.
- **Any `NEXT_PUBLIC_…`** (e.g. `NEXT_PUBLIC_VAPI_PUBLIC_KEY`,
  `NEXT_PUBLIC_VAPI_ASSISTANT_HVAC/MEDSPA/LAW`, `NEXT_PUBLIC_API_BASE_URL`,
  `NEXT_PUBLIC_SUPABASE_*`) — these are **frontend** env vars. They belong
  in **Vercel** (Step 3b). The API doesn't read them.
- **`SECRET_KEY`** — appeared in earlier versions of this runbook, but the
  current `api/app/core/config.py` doesn't read it. Skip.

#### Raw-editor paste for the minimum prod set

```env
ENV=prod
DEBUG=false
CORS_ORIGINS=https://business.avansa.ai
DATABASE_URL=postgresql+asyncpg://postgres.<ref>:<pw>@aws-<N>-us-west-2.pooler.supabase.com:5432/postgres
SUPABASE_URL=https://<ref>.supabase.co
SUPABASE_SERVICE_ROLE_KEY=sb_secret_...
OPENAI_API_KEY=sk-...
LLM_PROVIDER=openai
ANTHROPIC_API_KEY=sk-ant-...
CHAT_LLM_PROVIDER=anthropic
ANTHROPIC_CHAT_MODEL=claude-haiku-5-5
WEBHOOK_URL=https://api.avansa.ai
LOG_TO_FILE=false
```

Add Vapi/Google/Twilio blocks on top of that only as you enable each
feature. Saving variables triggers an automatic redeploy.

After the redeploy:
```bash
curl https://<your-railway-domain>/healthz   # should return 200
```
If you get 500, check **Deployments → View Logs** — almost always a
typo'd env var name (pydantic-settings is case-insensitive but spelling
matters) or a wrong `DATABASE_URL`.

### 2d. Get Your Railway URL

1. **Settings** → **Networking** → **Generate Domain**
2. Note the URL: e.g. `avansa-api-production.up.railway.app`
3. Test: `curl https://avansa-api-production.up.railway.app/healthz`

### 2e. Custom Domain

1. From the project canvas, click the **service tile** to open its right-side panel. **Not** the Project Settings gear in the left sidebar — that's project-wide and has no Networking tab. (Easy to land on by accident.)
2. **Settings** tab → scroll to **Networking** → **Public Networking** → **+ Custom Domain**.
3. Enter `api.avansa.ai`.
4. **Port:** Railway autodetects from the running container — accept its suggestion (`8080 (uvicorn)`). The Dockerfile binds uvicorn to `$PORT`, which Railway injects as 8080 by default, so the "Railway magic" detection is correct.
5. **Add Domain.** Railway responds with **two** DNS records — a CNAME and a TXT verification record. **Both are required**; the cert stays Pending until both resolve.

| Type | Name | Value |
|---|---|---|
| CNAME | `api` | `<unique-id>.up.railway.app` — the exact value Railway shows. **Per-service, not the generic `cname.railway.app`** that older docs (and Railway's own help chatbot) suggest. |
| TXT | `_railway-verify.api` | `railway-verify=<long-string>` — paste the whole value including the `railway-verify=` prefix. |

> **Why the TXT is required.** Railway added the `_railway-verify` check to
> prevent domain takeover — without it, anyone who guessed your service's
> CNAME target could point a domain they don't own at your service. CNAME-
> only setups (per older runbooks) no longer get a cert issued.

Leave the existing `*.up.railway.app` domain in place — it stays valid and is a useful debugging fallback.

Add the records in Step 4, then watch the cert status flip **Pending → Issuing → Active** (usually under 5 min once DNS resolves). Verify with `curl https://api.avansa.ai/healthz` once Active — curling before then yields a cert error and looks broken when it isn't.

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

1. **Settings** → **Domains** → **Add domain** → `business.avansa.ai`
2. Vercel shows a CNAME target — add it to DNS (Step 4 below)

### 3d. `www.avansa.ai` redirect

`www.avansa.ai` 308-redirects to `avansa.ai`, keeping the path
(`www.avansa.ai/terms` → `avansa.ai/terms`). Set up 2026-10-20. It takes two
pieces, and both must exist:

- **Namecheap:** CNAME `www` → `cname.vercel-dns.com` (this one was already
  there).
- **Vercel:** `www.avansa.ai` added to the **`avansa`** project (the landing
  page's) with *Redirect to* `avansa.ai`, status 308. This was the missing
  piece: with only the DNS record, Vercel received the requests but had no
  certificate for `www`, so browsers failed with a certificate error and the
  page never loaded.

Dashboard: project `avansa` → **Settings** → **Domains** → **Add** →
`www.avansa.ai` → choose the redirect to `avansa.ai`. Or from the CLI, run
inside `web/landing/` (linked to the project):

```bash
vercel api /v10/projects/avansa/domains -X POST \
  -F name=www.avansa.ai -F redirect=avansa.ai -F redirectStatusCode=308
```

Verify (the certificate is issued within a minute or two):

```bash
curl -sI https://www.avansa.ai | grep -iE '^HTTP|^location'   # 308, location: https://avansa.ai/
curl -sL -o /dev/null -w '%{url_effective}\n' http://www.avansa.ai/terms   # https://avansa.ai/terms
```

---

## Step 4 — DNS

`avansa.ai` is registered at Namecheap and DNS is managed there too. Confirm
whose nameservers are authoritative before adding records — if you ever
delegated nameservers to Vercel or Cloudflare, you'd add the records there
instead:

```bash
dig NS avansa.ai +short
```

- `dns1.registrar-servers.com` / `dns2.registrar-servers.com` → **Namecheap** (use the worked example below)
- `ns1.vercel-dns.com` / `ns2.vercel-dns.com` → **Vercel** (Project → Settings → Domains → DNS Records)
- `*.ns.cloudflare.com` → **Cloudflare** (DNS tab). **Set the proxy icon to gray/DNS-only** on both Railway records, or Let's Encrypt won't issue because Cloudflare terminates TLS in front.

### Records to add

Three records for the API host, plus one CNAME for the dashboard:

| Type | Host / Name | Value | Purpose |
|---|---|---|---|
| CNAME | `api` | `<id>.up.railway.app` — exact value Railway showed in Step 2e | API host |
| TXT | `_railway-verify.api` | `railway-verify=<long-string>` — full value from Step 2e | Railway domain-ownership verification |
| CNAME | `business` | `cname.vercel-dns.com` (Vercel may show a project-specific target such as `<id>.vercel-dns-017.com`; use what it shows) | Front Office host: landing page + dashboard (used by Step 3c). Replaced `app` on 2026-10-27, then `frontoffice` on 2026-10-28. |
| CNAME | `www` | `cname.vercel-dns.com` | `www.avansa.ai` → `avansa.ai` redirect (Step 3d) |

TTL: **300 seconds** while setting up — faster feedback if you typo a target. Raise to 3600 once stable.

### Worked example — Namecheap

1. Sign in → **Domain List** → **Manage** next to `avansa.ai`.
2. Top tabs → **Advanced DNS**.
3. Scroll to **Host Records**. Leave existing rows alone (the apex rows pointing at Vercel for the landing page).
4. Click **ADD NEW RECORD** for each row in the table above. Per row:
   - **Type:** pick `CNAME Record` or `TXT Record` from the dropdown.
   - **Host:** just the subdomain — `api`, `_railway-verify.api`, `business`. Don't include `.avansa.ai`; Namecheap appends the apex automatically. Hover preview should show the full FQDN ending in `.avansa.ai` exactly once.
   - **Value:** paste raw — no quotes needed, even for the long TXT string.
   - **TTL:** `5 min`.
5. **Click the green checkmark at the right edge of each row to save it.** Namecheap saves rows individually — leaving the page without checkmarks discards unsaved rows (they show a red X until saved).

Namecheap-specific gotchas:

- **Conflicting A record for `api`:** DNS forbids A and CNAME at the same host. If a stale `A` record exists for `api`, delete it first.
- **Apex CNAME warning:** Namecheap may flag CNAMEs on apex domains. Ignore — that's for `@`, not `api`/`business`.
- **TXT value length:** the railway-verify string is long but well under Namecheap's 255-char-per-segment limit. Paste raw.

### Verify

Propagation is usually 1–5 min:

```bash
dig api.avansa.ai +short                     # expect <id>.up.railway.app then an IP
dig _railway-verify.api.avansa.ai TXT +short # expect "railway-verify=..."
dig business.avansa.ai +short             # expect cname.vercel-dns.com then an IP
```

Once all three resolve, Railway flips the cert to **Active** within a minute and `curl https://api.avansa.ai/healthz` returns 200.

---

## Step 5 — Login Page (Dashboard Auth)

The dashboard ships with a built-in login flow:

- `web/app/app/login/page.tsx` — Server Component wrapper that calls
  `redirectIfAuthed()` (bounces already-signed-in users to `/overview`),
  then renders the form. The actual form is the Client Component
  `web/app/app/login/login-form.tsx` (it needs `useState` + the browser
  Supabase client). Sign in with one of the seed-defined users from
  Step 1e (the prod demo creds are `avansa.biz1@gmail.com` /
  `avansa-test-2026`).
- `web/app/lib/require-auth.ts` — `requireAuth()` and `redirectIfAuthed()`
  helpers. Each protected page calls `requireAuth()` as the first line of
  its Server Component body. Cookie match is `sb-*-auth-token` so the
  Supabase project ref isn't hard-coded.
- **No `middleware.ts`.** Next.js 14.2 middleware runs in the Edge runtime,
  and the dashboard's Edge bundle was crashing with
  `ReferenceError: __dirname is not defined` even after stripping
  `@supabase/ssr`. The auth gate runs in pages/layouts (Node runtime)
  instead — the real security boundary is in `lib/server-api.ts`, which
  validates the Supabase JWT on every backend call via
  `supabaseServerFromCookies`. A forged session cookie gets past the
  redirect but bounces at the data layer; the layer that matters is
  intact. See `lib/require-auth.ts` header comment for the full
  reasoning.
- `web/app/lib/api.ts` + `lib/server-api.ts` — both pull the Supabase
  session JWT and send it as `Authorization: Bearer <jwt>`.
- `web/app/components/nav/business-switcher.tsx` — only platform admins
  get the `avansa_acting_biz` cookie set. For regular owners the
  component actively **clears** any stale value on every load, so an
  owner who previously had an admin session never carries a stale
  acting-business header that the backend would 403. (See
  `tasks/lessons.md` L8 — cookies are per-origin; this matters when
  adding a custom domain.)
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
open https://business.avansa.ai

# Three things to confirm:
#  1. Visiting / or /overview without a session → redirects to /login
#  2. Sign in as avansa.biz1@gmail.com / avansa-test-2026 → lands at
#     /overview with Mike's HVAC KPIs populated
#  3. Sign out (sidebar) → returns to /login; direct visits to /overview
#     redirect back to /login
```

---

## Rotating server secrets

LLM, Vapi and Twilio keys are covered in `docs/LLM_KEYS_SETUP.md`. These
three are the most powerful secrets Front Office holds. Prod and dev are
separate everywhere: prod is Supabase project `pcdvndxlyfpnrmouyksb` and GCP
project `avansa-ai-prod`; dev is Supabase `ugdajhafiuvrbneyzbdk` and GCP
`avansa-ai-dev` (both GCP projects are under david@avansa.ai). Dev values
live only in `api/.env`; local dev uses a localhost Postgres, so there is
no dev DB password to rotate. Save each new value in Apple Passwords as
`avansa-frontoffice-<provider>-<env>`.

The dev Supabase project is on the free tier and **pauses when idle**:
its hostname stops resolving and its API Keys page shows no keys. Resume
it from the dashboard before rotating anything there.

| Secret | Rotate | Downtime |
|---|---|---|
| `GOOGLE_CLIENT_SECRET` | Google Auth Platform → **Clients** → the Web Backend client → **Add secret** (the full value is shown only once, on that page). Update Railway / `api/.env`, then **Disable** and **Delete** the old secret. | None. Owners' saved Calendar connections keep working. |
| `SUPABASE_SERVICE_ROLE_KEY` | **Settings → API Keys → New secret key** (names allow only letters, digits and `_`). Update Railway / `api/.env`, then delete the old key. | None. Users stay signed in. |
| DB password (inside `DATABASE_URL`) | **Database → Settings → Reset database password**. Copy the generated password *before* confirming, then rebuild `DATABASE_URL` with only the password replaced (URL-encoded) and set it in Railway right away. | Yes, from the reset until the redeploy finishes (about 2–3 min). |

How to check each one without touching real data:

- **Google secret:** POST to `https://oauth2.googleapis.com/token` with
  the client ID, the secret and a fake refresh token. `invalid_grant`
  means Google accepted the secret; `invalid_client` means it's wrong.
- **Supabase secret key:** `GET <SUPABASE_URL>/auth/v1/admin/users?per_page=1`
  with the key in both `apikey` and `Authorization: Bearer`, the same way
  `supabase_admin.py` sends it. Expect 200, or 401 for a deleted key.
- **DB password:** open an asyncpg connection and run `select 1` with the
  new URL before writing it to Railway. After the redeploy, check that
  `/healthz` returns 200 and that a prod chat turn returns a
  `conversation_id`, which proves database writes work.

Legacy JWT-based API keys (`anon`, `service_role`) are **disabled** in
both projects. The dashboard uses the `sb_publishable_` key and the API
uses `sb_secret_`, so nothing needs them. If something old breaks with a
401, **Settings → API Keys → Legacy** has a re-enable button.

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
