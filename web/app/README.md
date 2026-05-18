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

# Optional: override the "Try the demo" button defaults.
NEXT_PUBLIC_DEMO_EMAIL=mike@mikeshvac.example.com
NEXT_PUBLIC_DEMO_PASSWORD=avansa-demo-2026
```

When Supabase env vars are **unset**, `middleware.ts` passes everything
through and the backend dev fallback (`api/app/core/auth.py`) returns Mike's
HVAC user. This keeps local development frictionless before Supabase is set
up.

When they **are set**, unauthenticated requests are redirected to `/login`.
The login page has a **Try the demo (Mike's HVAC)** button that pre-fills the
demo credentials and signs in — used by a16z partners and any other
click-through reviewer.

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
6. Click **Try the demo** → should land on `/overview` with seeded data.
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

Pages are **Server Components by default**. The `leads/` and `bookings/` pages
demonstrate the "live API with demo fallback" pattern — if the API is down,
the page shows seeded demo data with an amber banner explaining why. This keeps
the dashboard demoable for a16z even if the backend is offline.

```ts
async function getLeads() {
  try {
    return { leads: await api.listLeads(), live: true };
  } catch {
    return { leads: demoLeads, live: false };
  }
}
```

## Brand

Navy `#0a1628` → blue `#3b82f6`. Matches the landing page in `web/landing/`.
Sidebar is the navy panel; main content is light slate-50.

## TODO before pilot

- [ ] Wire Inbox detail pane to `/api/v1/conversations/{id}`
- [ ] Lead detail drawer with timeline
- [ ] Booking edit / reschedule / cancel forms
- [x] Auth (Supabase) — `/login` + middleware route guard + JWT in API calls
- [ ] Real-time updates for inbox (SSE or WebSocket)
- [ ] Mobile sidebar (hamburger)
