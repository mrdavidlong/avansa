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
- [ ] Auth (Supabase or Clerk) — currently uses API dev fallback
- [ ] Real-time updates for inbox (SSE or WebSocket)
- [ ] Mobile sidebar (hamburger)
