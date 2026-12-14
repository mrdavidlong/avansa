# LLM Provider Keys — OpenAI & Anthropic

Practical guide for creating dev/prod API keys for the two LLM providers
Avansa supports, with the right isolation, ownership, and spend controls.

## Why two environments matter

Same reasoning that gave us `avansa-dev` and `avansa-prod` Supabase
projects (`docs/SUPABASE_SETUP.md`):

1. **Independent revocation.** Keys leak — committed to `.env`, pasted in a
   screenshot, dropped in shell history. A dev-side leak shouldn't force
   you to rotate prod and incur an outage. Separate keys decouple the two.
2. **Per-environment spend caps.** Cap dev usage low (~$20/month) so a
   runaway test loop or accidental re-embed doesn't drain prod's budget.
   Prod gets headroom.
3. **Cost attribution.** Separate usage lines tell you what prod actually
   costs vs your experimentation. Useful signal as you grow.
4. **Rate-limit isolation.** Dev experiments don't compete with prod
   traffic for rate-limit budget.

Both providers expose **per-environment containers** (OpenAI calls them
*Projects*, Anthropic calls them *Workspaces*) that scope keys, usage,
limits, and members. Use them — don't generate keys at the org level.

---

## OpenAI

### Setup (one-time)

1. OpenAI dashboard → **Settings → Projects** → **Create project**.
2. Create two projects:
   - `avansa-dev`
   - `avansa-prod`
3. (Optional but recommended.) For each project: **Settings → Limits** →
   set a monthly budget cap. Suggested starting points: dev ≈ $20/mo, prod
   based on expected traffic.

### Create the prod API key

1. Top-left switcher → select **avansa-prod**.
2. Sidebar → **API keys** → **Create new secret key**.
3. **Owned by: Service account** (not "You"). A user-owned key gets
   disabled if you ever leave the org or rotate accounts; a service-account
   key belongs to the project and survives. This is the correct prod
   pattern.
   - When owned by a service account, OpenAI doesn't expose the per-key
     "Restricted / All / Read only" picker — keys are scoped to **"Read
     and write API resources"** within the project. That's fine: the
     project scoping already bounds the blast radius.
4. **Name**: `avansa-frontoffice-railway-prod` (who uses it and where).
   **Project**: `avansa-prod` (double-check —
   selecting the project from the project switcher doesn't always carry
   into the dialog).
5. Click **Create** → copy the `sk-…` value **once** (shown only at
   creation). Store in Apple Passwords as `avansa-frontoffice-openai-prod`
   (username: the project name).

### Create the dev API key

Repeat the prod flow with `avansa-dev` selected. Service account is also
fine for dev (consistency), or use a user-owned key — either works since
dev is tied to your machine anyway.

### Where each key goes

| Key | Env var | Location |
|---|---|---|
| dev | `OPENAI_API_KEY` | `api/.env` (gitignored) |
| prod | `OPENAI_API_KEY` | Railway **Variables** tab (also passed inline to the one-time `make seed` against prod DB) |

---

## Anthropic

Anthropic's model is slightly different from OpenAI's — **keys are owned
by workspaces, not by service accounts.** That's spelled out at the top of
the API Keys page: *"API keys are owned by workspaces and remain active
even after the creator is removed."* Service accounts are
non-human *members* of a workspace, not direct key owners — they exist so
you can grant a workspace role to a non-person identity.

The practical end state is the same as OpenAI: per-environment isolation,
keys that survive user departure, clean spend attribution. The mechanism
is just "workspace-owned keys" rather than "service-account-owned keys."

### Setup (one-time)

1. Anthropic Console → top-left workspace switcher → **+ Create
   workspace**.
2. Create two workspaces:
   - `avansa-dev`
   - `avansa-prod`
3. (Optional but recommended.) For each workspace: **Limits** → set a
   monthly usage cap.

### Create the service account (org-level, one-time)

Service accounts are created **at the org level**, then *attached* to
specific workspaces. The workspace-level **Service accounts** page only
has an "Add" button (no "Create"), which trips people up.

1. **Back to app** → **Organization settings** → **Service accounts**.
2. **Create service account** → name it `avansa-prod-api`. Repeat for
   `avansa-dev-api`.

### Attach each service account to its workspace

1. Switch into the **avansa-prod** workspace.
2. **Manage → Service accounts** → **Add service account** → pick
   `avansa-prod-api` → role **Workspace Developer**. (Workspace User is
   read-only and can't create keys.)
3. After attaching, open the service account's full page and verify the
   **Workspaces** section shows **only `avansa-prod`** — Anthropic
   sometimes auto-attaches new service accounts to the **Default**
   workspace, which breaks per-environment attribution. Trash the Default
   row if it's there. (If the trash icon misfires, hard-refresh, or remove
   from the Default workspace's Service accounts page instead.)
4. Repeat for `avansa-dev-api` → attach only to `avansa-dev`.

### Create the API key

1. In the **avansa-prod** workspace → **Manage → API keys** → **Create
   key** → name `avansa-prod` → copy the `sk-ant-…` value once.
2. The new row will show **Workspace: avansa-prod** (✅ correct) and
   **Created by: <your name>** (just audit metadata — the workspace owns
   the key).
3. Repeat in `avansa-dev` for the dev key.

### Where each key goes

| Key | Env var | Location |
|---|---|---|
| dev | `ANTHROPIC_API_KEY` | `api/.env` (gitignored) |
| prod | `ANTHROPIC_API_KEY` | Railway **Variables** tab |

> **Anthropic is optional in current setup.** With `LLM_PROVIDER=openai`
> and no `CHAT_LLM_PROVIDER`, the API only uses OpenAI; `ANTHROPIC_API_KEY` is unused. Set it now to
> avoid scrambling later if you switch providers, but you can also defer.

---

## Hygiene rules (both providers)

- **Never commit keys.** `.env` files are gitignored; keep them that way.
  `git check-ignore api/.env` should always print the file.
- **Never paste a key (or a `DATABASE_URL` with a password) into a
  screenshot or chat.** Treat the dashboard URL bar as the only safe
  place a key appears in plaintext.
- **Single-quote command-line uses.** When passing a key inline (e.g.
  `make seed`), wrap it in `'single quotes'`. Double quotes still expand
  `$var` / backticks, which can mangle keys that contain `$`.
- **Prefix sensitive commands with a space.** If zsh's
  `setopt HIST_IGNORE_SPACE` is on, the line won't be recorded in
  `~/.zsh_history`.
- **Label in Apple Passwords** as `avansa-frontoffice-<provider>-<env>`
  (e.g. `avansa-frontoffice-openai-prod`), with the project or workspace
  as the username and a note saying which config holds it. The Personal
  AI Assistant uses `avansa-assistant-…`, so the two products' keys never
  get mixed up.
- **Rotate after any leak.** Generate a new key in the dashboard and
  update every place that holds it:
  - Railway Variables (`avansa` service, prod)
  - `api/.env` (dev)
  - `api/.env.prod` (local, gitignored). `make migrate-prod`,
    `scripts/onboard_business.py` and `provision_phones.py` read it, so it
    holds prod `VAPI_API_KEY`, `VAPI_WEBHOOK_SECRET` and `DATABASE_URL`.
    It was missed in the 2026-10-22 rotation and kept the old Vapi key,
    the old webhook secret and the old DB password.
  - GitHub Actions secrets `OPENAI_API_KEY` / `ANTHROPIC_API_KEY`, used by
    the evals workflow. These are easy to forget because evals only run
    by hand: set them with `gh secret set` from the dev key.
  - Apple Passwords

  Check the new key works in each place (a `GET /v1/models` returning 200,
  plus a prod chat turn), then **revoke the old key** and check again.
  Revocation is the only step that actually closes the leak. Any other
  copy you missed shows up as a 401 right away.

  Before you revoke, list **every** key in the org and match each one by
  SHA-256 fingerprint to a place that uses it. A key nothing matches is
  an old one to revoke; a key you can't account for is a copy you missed.
  On 2026-10-22 the old Vapi prod key (`Avansa-Prod` in org `avansa-prod`)
  stayed live after the rotation because only one key was revoked.
- **Vapi's dashboard can show the previous org's keys after you switch
  orgs.** Reload the page (⌘R) after switching, and check the org name
  above the key list before you copy or delete anything. Front Office
  prod is org `avansa-prod`; the Personal AI Assistant uses
  `avansa-assistant-prod` and `avansa-assistant-dev`.
- **Supabase, Google OAuth and DB password** rotate differently, and the
  DB password causes a short outage. See "Rotating server secrets" in
  `docs/PRODUCTION_SETUP.md`.
- **Ideas to make rotation faster** (a rotation script, batching,
  1Password) are parked in `docs/BACKLOG.md` Group B #37.

---

## Quick audit checklist

When you're done, you should have:

- [ ] OpenAI: 2 Projects (`avansa-dev`, `avansa-prod`), each with one
      service-account key. No keys in the Default project.
- [ ] Anthropic: 2 Workspaces (`avansa-dev`, `avansa-prod`), each with one
      API key. Each service account (`avansa-*-api`) attached to **only**
      its matching workspace.
- [ ] All four keys in Apple Passwords with clear labels.
- [ ] Dev keys in `api/.env`, prod keys in Railway Variables.
- [ ] Spend caps configured in both providers' dashboards.

---

## Related

- `docs/PRODUCTION_SETUP.md` Step 2c — where prod keys plug into Railway.
- `docs/SUPABASE_SETUP.md` — same dev/prod isolation pattern for Supabase
  auth + database.
- `api/.env.example` — full env var reference.
- `api/app/core/config.py` — what the API actually reads (source of
  truth for env var names).
