# Avansa Dashboard

Next.js 14 (App Router) dashboard for Avansa. Tailwind + shadcn/ui style.

## Quickstart

```bash
# Install deps
pnpm install

# Run dev server
pnpm dev
# → http://localhost:3000  (redirects to /overview)
```

The dashboard expects the API at `http://localhost:8000` by default. Override
with `NEXT_PUBLIC_API_BASE_URL` in `.env.local`.

## Auth (Supabase)

The dashboard uses Supabase Auth. Configure in `web/app/.env.local`:

```env
NEXT_PUBLIC_API_BASE_URL=http://localhost:8000
NEXT_PUBLIC_SUPABASE_URL=https://<project>.supabase.co
NEXT_PUBLIC_SUPABASE_ANON_KEY=<anon-key>
```

Auth gating runs **in pages and layouts**, not in middleware. Each
protected page calls `requireAuth()` from `lib/require-auth.ts` as the
first line of its Server Component body; `/login` calls
`redirectIfAuthed()` to bounce already-signed-in users to `/overview`.
The helpers check for an `sb-*-auth-token` cookie (Supabase project ref
isn't hard-coded). See `lib/require-auth.ts` for why we chose
page-level over Edge middleware — the short version is that Next.js
14.2's Edge bundle crashed on `__dirname is not defined` and the real
security boundary is in `lib/server-api.ts`, which validates the JWT on
every backend call.

When Supabase env vars are **unset**, `lib/supabase.ts` reports
`isSupabaseConfigured()=false`, the login form surfaces a clear error,
and the backend's dev fallback (`api/app/core/auth.py`, active when
`ENV=dev` and no `Authorization` header) returns Mike's HVAC user. This
keeps local development frictionless before Supabase is set up.

When they **are set**, unauthenticated requests are redirected to `/login`.
Sign in with one of the seeded demo users (see `docs/PRODUCTION_SETUP.md`
Step 1e for the email/password matrix).

`BusinessSwitcher` only writes the `avansa_acting_biz` cookie for
platform admins. For regular owners it actively clears any stale value
on load — backend 403s the `X-Avansa-Acting-Business-Id` header for
anyone who isn't an admin, so leaving a stale cookie around would break
every API call on a fresh domain. (Cookies are per-origin — see
`tasks/lessons.md` L8 for why this matters when adding custom domains.)

Sign out is in the sidebar footer.

See `docs/PRODUCTION_SETUP.md` Step 1e for how to create the Supabase users
that match the seeded `users` table rows.

### Testing the auth flow locally

1. Set the three `NEXT_PUBLIC_SUPABASE_*` vars in `web/app/.env.local`.
2. Set `SUPABASE_JWT_SECRET` in `api/.env` (same project's JWT secret).
3. `cd api && make migrate && make seed` (with `DEMO_OWNER_AUTH_PROVIDER_ID`
   in `.env` if you want the link pre-baked).
4. `cd api && make dev` and `cd web/app && pnpm dev` in separate terminals.
5. Visit `http://localhost:3000` → should redirect to `/login`.
6. Sign in as `avansa.biz1@gmail.com` / `avansa-test-2026` → land on
   `/overview` with seeded Mike's HVAC data.
7. Open DevTools → Network: requests should carry `Authorization: Bearer
   ey…`.
8. Click **Sign out** → back to `/login`. Direct visits to `/overview`
   redirect to `/login`.

## Routes (matches PRD §7 IA)

| Path          | Page                                       |
| ------------- | ------------------------------------------ |
| `/overview`   | KPIs, recent activity, needs attention     |
| `/inbox`      | Unified chat / phone / SMS conversations   |
| `/leads`      | Pipeline with stage, source, score         |
| `/bookings`   | Upcoming appointments + sync state         |
| `/followups`  | Due / overdue / scheduled outreach         |
| `/settings`   | Business profile, channels, agents, RAG    |

Agents lives **inside Settings**, not as a top-level nav item — per the PRD v3
decision to treat agent config as a setup-time concern.

## Structure

```
web/app/
├── app/                    # App Router pages
│   ├── layout.tsx          # Sidebar + main shell
│   ├── page.tsx            # Redirects to /overview
│   ├── globals.css
│   ├── overview/page.tsx
│   ├── inbox/page.tsx
│   ├── leads/page.tsx
│   ├── bookings/page.tsx
│   ├── followups/page.tsx
│   └── settings/page.tsx
├── components/
│   ├── nav/sidebar.tsx     # Client component (uses pathname)
│   └── ui/
│       ├── card.tsx
│       └── page-header.tsx
├── lib/
│   ├── api.ts              # Typed fetch wrapper for the FastAPI backend
│   └── utils.ts            # cn() helper
├── package.json
├── tsconfig.json
├── tailwind.config.ts
├── postcss.config.js
├── next.config.js
└── components.json         # shadcn config
```

## Data fetching pattern

Pages are **Server Components by default**. Each page wraps its data
fetch in `try/catch` and logs failures to stdout (visible in Vercel
runtime logs as `[<page>/page] failed to load <thing>: <err>`). Empty
data renders the empty state; the error stays diagnosable.

```ts
async function getLeads() {
  try {
    const sapi = await serverApi();
    return { leads: await sapi.listLeads() };
  } catch (err) {
    console.error("[leads/page] failed to load leads:", err);
    return { leads: [] };
  }
}
```

**We deliberately don't fall back to demo data on error.** An earlier
version did, and on `app.avansa.ai` it masked a real 403 (backend
rejecting `X-Avansa-Acting-Business-Id` from a non-admin) with
plausible-looking fake rows. Empty + log line localizes the bug in
one Vercel log view; demo rows hide it. The empty state is also the
honest signal for a brand-new business with no real data yet.

## Brand

Navy `#0a1628` → blue `#3b82f6`. Matches the landing page in `web/landing/`.
Sidebar is the navy panel; main content is light slate-50.

## TODO before pilot

- [ ] Wire Inbox detail pane to `/api/v1/conversations/{id}`
- [ ] Lead detail drawer with timeline
- [ ] Booking edit / reschedule / cancel forms
- [x] Auth (Supabase) — `/login` + per-page `requireAuth()` guard + JWT in API calls
- [ ] Real-time updates for inbox (SSE or WebSocket)
- [ ] Mobile sidebar (hamburger)
