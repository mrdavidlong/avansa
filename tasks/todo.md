# Docs sync — bring docs current with prod deploy + today's fixes

> ✅ **COMPLETE — verified 2026-06-05.** All Tier 1 + Tier 2 items below
> are done and committed; checkboxes are ticked to match the Review
> section at the bottom (they had been left unchecked, which made this
> queue look pending). Spot-checked the four highest-value claims against
> the live docs: only the one intentional `middleware.ts` mention remains
> in `docs/PRODUCTION_SETUP.md`, no `(TBD)` on prod domains in `README.md`,
> `ARCHITECTURE.md` uses `/api/v1/vapi/webhook`, and the
> `provision_phones.py` bulk subsection exists in `docs/vapi-setup.md`.
> Tier 3 is intentionally deferred. Nothing actionable here.

## Tier 1 — actively misleading (would steer a new contributor wrong)

- [x] **`docs/vapi-setup.md` § "Webhook secret (production)"** — completely rewrite.
      Current text says "open the assistant → Server → set a Webhook Secret"
      (per-assistant approach we explicitly moved away from). Real prod:
      org-level Custom Credential under Settings → Integrations →
      Server Configuration → Bearer Token, bound from Settings →
      Organization → General → Authorization. Document the multi-auth
      validator (`X-Vapi-Secret`, `Authorization: Bearer`, `X-Vapi-Signature`
      HMAC) and the dev short-circuit on `ENV=dev`. Cross-link from
      `PRODUCTION_SETUP.md`.

- [x] **`docs/PRODUCTION_SETUP.md` Step 5** — references
      `web/app/middleware.ts` (file deleted today). Replace with the current
      layout/per-page `requireAuth()` pattern (`lib/require-auth.ts`).

- [x] **`web/app/README.md`** — same `middleware.ts` reference; update Auth
      section to describe `requireAuth()` + `redirectIfAuthed()` helpers and
      the cookie-clearing logic that just shipped (L8 context).

- [x] **`docs/ARCHITECTURE.md` § "Endpoints" table (line ~290)** — lists
      `/voice/webhook` + `/voice/tool-call` (never existed). Real endpoint is
      `POST /api/v1/vapi/webhook`, single handler for both lifecycle events
      and tool calls. One-line fix.

## Tier 2 — drift that hurts the next contributor a little

- [x] **`README.md`** — Deployment table line 200-205. Drop "(TBD)" from
      `app.avansa.ai` and `api.avansa.ai`; both are live with valid certs.
      Update Status block (line 209-212) to "May 2026 → prod-deployed,
      pilot-ready" instead of "skeletons in place."

- [x] **`docs/vapi-setup.md` § "Connecting a business to Vapi"** — currently
      only documents the dashboard "Get Your AI Phone Number" flow.
      Add a "Bulk-provision via script" subsection pointing at
      `api/scripts/provision_phones.py` with the prod invocation pattern
      and the idempotency check (skips only when both `vapi_phone_number`
      AND `vapi_phone_number_id` are set — per L5).

- [x] **`docs/PRODUCTION_SETUP.md` Step 2c VAPI block** — `VAPI_WEBHOOK_SECRET`
      currently buried in one-line table entry. Expand: how to generate
      (`python -c "import secrets; print(secrets.token_urlsafe(48))"`),
      that it must match what's bound in the org-level Custom Credential,
      and what symptoms a mismatch produces (401 on every webhook, dashboard
      shows zero new conversations/leads after a call).

## Tier 3 — defer unless asked

- `docs/ARCHITECTURE_DETAILS.md` — haven't read it yet for staleness;
  it's 29KB, scanning that costs context. Skip unless user calls it out.
- `docs/PRD.md` — product spec, no prod-deploy implications.
- `CHANGES.md` — assumptions log for one feature branch; not a general
  changelog. Don't expand its scope.
- `CONTRIBUTING.md` — haven't checked; likely fine.
- `vapi/README.md` — already current after recent edits per skim.
- `api/README.md` — verified the `X-Avansa-Dev-Admin` flow it documents
  still works (`api/app/core/auth.py:236`). Current.

## Out of scope (different task, deferred)

- Company name in left nav, first/last name on `users`, profile editing.
- Google OAuth Calendar integration runbook.

## Review section

All 7 planned tasks completed plus one drive-by:

1. ✅ `docs/vapi-setup.md` — rewrote "Webhook secret" → "Webhook
   authentication" with org-level Custom Credential flow, the 3 accepted
   auth shapes the validator supports, mismatch symptoms, and the
   `.env` inline-comment trap.
2. ✅ `docs/PRODUCTION_SETUP.md` Step 5 — removed `middleware.ts`
   references; documented `requireAuth()` + `redirectIfAuthed()` and
   the `BusinessSwitcher` cookie-clearing behavior.
3. ✅ `web/app/README.md` — Auth section, data-fetching pattern (removed
   "demo fallback" — that's gone now), and TODO checkbox all updated.
4. ✅ `docs/ARCHITECTURE.md` endpoints table — `/voice/webhook` →
   `/api/v1/vapi/webhook`, with the message-type list and auth pointer.
5. ✅ `README.md` — dropped "(TBD)" from both prod domains; added Vapi
   prod-org line; replaced "skeletons in place" with "pilot-ready."
6. ✅ `docs/vapi-setup.md` — added "Bulk-provision via script
   (`provision_phones.py`)" subsection with prod invocation, idempotency
   rule (the L5 lesson), and Vapi inventory failure mode.
7. ✅ `docs/PRODUCTION_SETUP.md` Step 2c — added dedicated
   `VAPI_WEBHOOK_SECRET` callout with generation command, mismatch
   symptoms, and `.env` inline-comment warning.
8. ✅ **Drive-by**: `docs/SUPABASE_SETUP.md:487` had one more stale
   `middleware.ts` reference in the Reference section — updated to
   point at `lib/require-auth.ts` and `login-form.tsx`.

Verification: `git diff --stat` shows 6 files. `grep -rn middleware.ts
docs/` returns one intentional mention in `docs/PRODUCTION_SETUP.md`
Step 5 (the **No `middleware.ts`** callout that explains the deletion)
— every stale "use middleware.ts" instruction is gone. No "(TBD)" on
prod domain entries, no per-assistant "Server Secret" instructions
remain as primary.

Next-day backlog still pending (out of scope today): company name in
left nav (component already fetches it via `api.getBusiness()`),
first/last name on `users`, profile editing, Google OAuth Calendar.
