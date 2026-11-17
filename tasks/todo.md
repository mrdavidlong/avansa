# Todo — Contacts and email campaigns (planned 2026-11-16)

Plan: `docs/plans/contacts-and-campaigns.md`. Full run approved 2026-11-16 (no checkpoints).
Open for David: Resend setup for customer email (docs/OPERATIONS.md §9); returning-caller greeting (BACKLOG).

- [x] M1 Contacts page (migration `contact_edits`)
- [x] M2 Caller types + Filtered view + nav link (returning-caller greeting deferred to BACKLOG)
- [x] M3 Lead outcomes: Booked / Quoted / Completed / Lost (migration)
- [x] M4 CSV import, duplicates, merge (migration)
- [x] M5 Email sending + replies to the AI (off in prod until David sets up Resend: OPERATIONS §9)
- [x] M6 Email campaigns (off in prod until email is set up)
- [x] CSV export of the contact list (asked 2026-11-17) + feature guide `docs/features/contacts.md`

---

# Todo — overnight fixes (2026-11-15, full run-through, merge on green)

David asked for every high-priority non-CRM fix except the tool-call viewer
(#4); another session is researching CRM/contacts.

- [x] Supabase: row-level security on all 22 prod tables, public roles revoked (PR #92), verified in prod
- [x] Prod Mike's HVAC: dead `business_phone` cleared
- [x] Toll-free re-verification: already approved (2026-11-11)
- [x] Test suite: SQLite type swap order-independent (PR #93)
- [x] Web chat resumes across page loads (PR #94), live on business.avansa.ai
- [x] Messages get their own times; phone lines use Vapi's (PR #95)
- [x] Google Calendar watch renewal job (PR #96); prod renewed 2 of 2, next run booked
- [x] Prompt: no "saved" without a saving tool; no invented scope (PR #97); evals 12/12 and 8/8; all 10 Vapi assistants redeployed, drift clean
- [x] Google Calendar blocks respected in availability (PR #98)
- [x] Least-busy technician offered (PR #99)
- [x] Skill filtering (#21a): `required_skills_json` on services, picked from staff skills in Settings (2026-11-16)
- [ ] Live transfer real-call test (BACKLOG P1): needs David's phone
- [ ] Sunday "next week"/"later" date bug (BACKLOG P2, found tonight)

---

# Todo — escalation build, full run-through (2026-11-08)

Plan: `docs/plans/escalation.md`. David chose a full run-through: merge each
phase only on passing tests (happy path + edge cases). Paging calls excluded.

- [x] Scheduler (PR #83): table + loop, deployed, prod startup verified
- [x] Phase 1a: emergency symptoms → escalation, fixed safety wording, confirming question
- [x] Phase 1b: repeat calls attach to the open escalation; one alert per emergency
- [x] Phase 1c: email sender + fallback when the alert SMS fails (code; live send waits on Resend team)
- [x] Phase 1: evals (component all 3/3 except a pre-existing create_lead skip, e2e handoff 3/3)
- [x] Phase 1: merged (PR #84), all 10 Vapi assistants redeployed, drift check clean
- [x] Phase 2.1: alert list table + migration, consent (YES/STOP) + vCard, fan-out, Team & alerts tab, emergency rules editor
- [x] Phase 2.1: merged (PR #85), prod migration verified (2 owners moved, consented)
- [x] Phase 2.2: claim links + page, "X is handling it", re-alert if unclaimed, after-hours holding
- [x] Phase 2.2: merged (PR #86), prod migration + claims API verified
- [x] Phase 2b: web chat takeover (claim page "Reply in chat", Inbox take over, widget polling)
- [x] Phase 2b: merged (PR #87, CI rerun after a GitHub 504 outage), prod migration verified
- [x] Phase 3: live transfer (in order, ≤3, 15s rings, heads-up text, call screening, fallback alert), off by default
- [ ] Phase 3: real-call test with David's phone (BACKLOG P1) before enabling for anyone
- [x] Docs: PRD §11/§13 (in PR #88), ARCHITECTURE, plan, BACKLOG
- [x] Prompt fix found by the drift check (PR #89); all 10 Vapi assistants redeployed, drift clean

---

# Todo — move Front Office to business.avansa.ai (2026-10-28)

Plain migration again, no redirects (no customers yet). "business" names the
audience and leaves room for follow-up, marketing and sales features next to
the receptionist. Twilio and Google list only `avansa.ai` and `api.avansa.ai`
URLs, so neither needs re-registering. `api.avansa.ai` unchanged.

- [x] Repo: every `frontoffice.avansa.ai` → `business.avansa.ai` (widget.js,
      company page, privacy link, CORS docs/tests, docs); history notes kept
- [x] Vercel: add `business.avansa.ai` to `avansa-dashboard`
- [x] DNS: `business` CNAME → `7b475d35bf8f9616.vercel-dns-017.com` (Namecheap)
- [x] Railway: `FRONTEND_BASE_URL` → business; `CORS_ORIGINS` has both while switching
- [x] Supabase Auth (avansa-prod): Site URL → business; business redirect URLs added
- [x] PR #66 + green CI + merge
- [x] Verify: landing and `/login` 200; avansa.ai links, widget.js and the privacy
      settings link point at business; widget chat on avansa.ai/demo answers
      (iframe from business); Vapi public key has no origin limit; CORS allows
      business only
- [x] Remove `frontoffice.avansa.ai` (Vercel domain, DNS, Supabase, CORS); it now 404s
- [x] Signed-in check: David signed in on business.avansa.ai as avansa.biz1;
      Settings loads; Google Calendar still connected (2026-10-28)

---

# Todo — move Front Office to frontoffice.avansa.ai (2026-10-27, "ship it")

Plain migration, no redirects (no customers yet). `api.avansa.ai` unchanged
(parked as BACKLOG #38).

- [x] Landing page → `web/app/public/landing.html`, served at `/` via rewrite
- [x] widget.js, privacy.html link, company page links → frontoffice
- [x] CORS fix (list, not substring) + regression test; docs updated
- [x] PR #62 + green CI + merge
- [x] DNS: `frontoffice` CNAME → `7b475d35bf8f9616.vercel-dns-017.com` (Namecheap)
- [x] Vercel: add `frontoffice.avansa.ai` to `avansa-dashboard`
- [x] Railway: `FRONTEND_BASE_URL`, `CORS_ORIGINS` → frontoffice
- [x] Supabase Auth: Site URL + redirect allow-list → frontoffice
- [x] Verify: `/` landing, `/login`, every avansa.ai link (200), widget chat on
      avansa.ai/demo (iframe from frontoffice, API reply), CORS refuses others
- [x] Signed-in check: David signed in; Settings loads; Google Calendar
      re-consent as avansa.biz1@gmail.com → token 200, new push channel,
      back on frontoffice.avansa.ai/settings, still connected
- [x] Remove `app.avansa.ai` (Vercel domain, DNS record, Supabase/CORS entries)

---

# Todo — Eval harness overnight run (2026-09-29 → 08:00 2026-09-30)

Plan: `docs/plans/eval-harness-overnight.md` (read fully first). Branch `eval-harness`, commit per item, no push.
Order: #1 → #2 → #3 → #6 → #7 → docs → #4 → #5.

- [x] #1 Stub LLM in `test_api_chat.py` + global `live_llm` guard + un-ignore in CI
- [x] #2 Scenario schema + golden set (JSON) + T2a scripted-model tests + T2b component evals
- [x] #3 Simulated customer + judge + LangSmith datasets/experiments (+ comparison experiment)
- [x] #6 Latency: per-turn metric in experiments + `scripts/latency_report.py`
- [x] #7 `.github/workflows/evals.yml` (nightly + dispatch, pass-rate gate)
- [x] Docs: `docs/EVALS.md`, OPERATIONS §4, `.env.example`, Makefile help
- [x] #4 `scripts/conversation_to_scenario.py`
- [x] #5 (measured; gate NOT shipped — see EVALS §10) Retrieval confidence gate (calibrated) + out-of-knowledge scenario
- [x] Morning summary `tasks/eval-run-summary.md` (committed)

LLM spend: ~$8.00 estimated / ~$10 cap (see tasks/eval-run-summary.md)

---

# Todo — split sentiment from "needs human follow-up"

Plan: `~/.claude/plans/how-about-making-the-purrfect-puffin.md`

Sentiment drops to three labels (`positive | neutral | negative`); "needs a human"
becomes its own filterable, resolvable state on the conversation, written by the
existing `handoff_to_human` tool.

## Step 1 — sentiment: drop `frustrated`
- [x] `api/app/agents/sentiment.py`: 3-value Literal, rewritten prompt, `prompt_version`
- [x] `web/app/lib/sentiment.ts`: 3 entries, drop the `actionable` flag
- [x] `web/app/app/inbox/page.tsx`: legend copy
- [x] `api/app/schemas/__init__.py`: label comment

## Step 2 — migration + model
- [x] `make revision m="add conversation escalation fields"`, review autogen
- [x] 4 columns on `conversations` + index on `escalation_status`
- [x] `Conversation` model fields

**→ CHECKPOINT 1 — reached 2026-09-26. 473 tests pass; migration round-trips.**

## Extra (requested mid-checkpoint, 2026-09-26)
- [x] Rename `PROMPT_VERSION` → `SENTIMENT_PROMPT_VERSION` (disambiguate from concierge.j2)
- [x] Eager sentiment scoring at end-of-call (`vapi.py`, outside the `if conv.lead_id:` block)
  - found + fixed a real bug via TDD: expired `updated_at` after the status-close
    flush raised `MissingGreenlet`; fixed with a targeted `db.refresh(conv,
    attribute_names=["updated_at"])`. See tasks/lessons.md L19 addendum.
- [x] docs/BACKLOG.md: removed the now-shipped "eager scoring" item; annotated
      the column-promotion item as deferred (tie it to the Overview KPI tile)
- [x] 475 tests pass (473 + 2 new webhook tests)

## Step 3 — the tool writes the escalation
- [x] `handoff_to_human` gains `trigger`, writes the columns, guards non-UUID conv id
- [x] Vapi tool schema in `agent_config_service.py` kept in step
- [x] redeploy prod Vapi assistants — ran 2026-09-27, `deployed=8 skipped=0 failed=0`
      (Glow Med Spa, Mike's HVAC, NuMe Aesthetics, Pacific Northwest Golf Centers,
      Sam Income Tax, Smith & Partners, Sunrise Dental of Bellevue, Vision Plus)

## Step 4 — API
- [x] schemas: 4 fields on `ConversationRead`, new `ConversationUpdate`
- [x] `GET /conversations?escalation_status=`
- [x] `PATCH /conversations/{id}`

**→ CHECKPOINT 2 — reached 2026-09-26. 488 tests pass (482 + 6 new). Vapi redeploy still pending explicit go-ahead.**

## Step 5 — UI
- [x] `lib/api.ts` types + methods
- [x] inbox list: badge, "Needs human" filter, drop dead `escalated` branch
- [x] inbox detail: banner + "Mark handled" server action

**→ CHECKPOINT 3 — reached 2026-09-26. 488 backend tests pass; web typecheck clean.**

## Step 6 — tests
- [x] extend `tests/agents/test_sentiment.py` (done inline with Step 1)
- [x] new `tests/agents/test_handoff_to_human.py` (done inline with Step 3)
- [x] extend `tests/test_api_conversations.py` (done inline with Step 4)
- [x] new `tests/test_api_vapi.py` cases for eager end-of-call scoring (extra work)

## Step 7 — docs + backlog
- [x] `docs/ARCHITECTURE.md`: rewrote "Conversation sentiment" (3 labels), added
      "Conversation escalation" section, updated version-status table + testing stance
- [x] `docs/ARCHITECTURE_DETAILS.md`: rewrote §3b, added §3c, updated data-model
      diagram, `handoff_to_human` tool writeup, file index, TOC
- [x] `docs/BACKLOG.md`: item #16 marked shipped (noting 2 scope differences from
      original design — no `escalated_at`, no Leads-list surface); removed the
      stale label-boundary eval item; marked "prompt version" + "eager end-of-call"
      items shipped; added the post-hoc reviewer pass and agent-tuning-dimension
      items (both explicitly deferred per the user's request)

## Blocked — needs explicit approval
- [x] **Vapi prod redeploy** — ran 2026-09-27 with explicit go-ahead
      (`cd api && set -a && . ./.env.prod && set +a && uv run make deploy-vapi`),
      `deployed=8 skipped=0 failed=0`. Every live phone assistant now has the
      `trigger`-bearing `handoff_to_human` schema.
      - [x] follow-up: diffed live `GET https://api.vapi.ai/assistant/{id}` against
            `render_vapi_assistant(...)` for Mike's HVAC and Sunrise Dental of
            Bellevue — both MATCH (system prompt, tools, model, voice, server
            URL all identical). No drift from this deploy. Ad hoc script only,
            not committed (per BACKLOG's "No automated check that live Vapi
            assistants match the rendered prompt" — a permanent
            `scripts/check_vapi_drift.py` is still open there).

## Final state (2026-09-26)
- 488 backend tests pass (started at 473 pre-checkpoint-1 baseline + 15 new)
- `web/app` typecheck clean
- Migration `49b9087bedef` verified round-trip (up/down/up) against real Postgres
- Lint: no NEW ruff errors introduced (baseline 385→383 after this branch); no
  NEW format violations; ESLint not configured in this repo (pre-existing gap)

---

# Deploy pipeline: auto-deploy + migration gate + CI (2026-09-27)

Plan: `~/.claude/plans/how-about-making-the-purrfect-puffin.md` (overwrote the
earlier sentiment/escalation plan in the same file — different task).

Triggered by a real incident: pushed code querying new columns before the
matching migration ran on prod; nothing tied a Railway deploy to `alembic
upgrade head`. Fixed live (`make migrate-prod`); this is the "make it
structurally impossible to repeat" follow-up.

- [x] `.github/workflows/ci.yml` — two jobs (api: pytest on 3.12; web: tsc),
      deliberately excludes `test_api_chat.py` (real LLM calls) and
      ruff/mypy/pnpm-lint (pre-existing debt, would start CI red). First real
      run failed on two unrelated bugs it caught (pnpm version detection,
      a wall-clock-flaky test) — fixed in a follow-up commit, now green.
- [x] `docs/BACKLOG.md` / `docs/PRODUCTION_SETUP.md` / `docs/OPERATIONS.md` —
      documented the actual working fix and the two dead ends tried first
- [x] Railway auto-deploy-on-push — confirmed already enabled (Settings →
      Deploy → "Auto deploys when pushed to GitHub")
- [x] Railway "Wait for CI" — confirmed enabled and working (a deploy was
      seen sitting in "Waiting for CI" and correctly skipped once when the
      linked GitHub Actions run was red)
- [x] **Migration gate — done via Settings → Deploy → Pre-deploy Command**
      (`uv run alembic upgrade head`), NOT a config file. Two dead ends tried
      and abandoned first, both instructive:
      - `api/railway.json` (Config as Code, `deploy.preDeployCommand`) —
        looked correct, silently never took effect. This service had
        apparently never used Config as Code before Railway closed new
        opt-ins on 2026-08-28; the dashboard lets you save a file path
        cosmetically, but nothing downstream reads it. Confirmed via the
        deploy's own resolved config showing no pre-deploy step at all.
      - `.railway/railway.ts` (Infrastructure as Code) via
        `railway config migrate` — `railway config plan` on the generated
        file showed it would delete all 30 prod env vars and disconnect the
        GitHub source (omitting a field there means "should not exist," not
        "leave alone"). Caught by the plan preview; nothing applied. Both
        files removed from the repo; root `package.json`/`node_modules`
        (added only to run `railway config plan`) removed too.
      - Confirmed working via deploy logs: `Starting Container` → alembic
        migration lines → `Stopping Container` → the real app container
        builds fresh and starts.

---

# Todo — reusable onboarding script + Clubhouse Golf demo (2026-10-02)

Branch `feat/onboard-business-script`. Run straight through; PR stops for review.

- [x] `api/scripts/onboard_business.py` (TOML spec → business) + `--discover`
- [x] Move PNW Golf / Sunrise / Sam into `api/scripts/businesses/*.toml`; drop seed_prospects.py
- [x] Clubhouse spec (booking_link mode, Trackman link), tests green
- [x] Seed dev + sanity-check the chat agent
- [x] Demo page `web/landing/clubhousegolf_demo.html` + home-page link
- [x] Docs: onboarding command + args (OPERATIONS.md), backlog items (form, API+page, pricing sync)
- [x] Prod: seed, provision 425 number, verify assistant
- [ ] PR (review-hold)

---

# Todo — LangSmith for Front Office (2026-10-22)

- [x] Rotate the CI key and the local dev key; delete unused and broken keys (ARCHITECTURE §11 key list)
- [x] Decide on prod tracing: **off for now**. The privacy policy (§4 providers, §5 Google data) doesn't cover LangSmith yet
- [x] Look up LangSmith retention: 14 days base, 180 days extended
- [x] Write up how to read dev traces (OPERATIONS §4) and the prod turn-on steps with draft policy wording (BACKLOG Group A #9)
- [ ] Later, when a pilot needs it: turn on prod tracing (BACKLOG Group A #9)

---

# Todo — Front Office key rotation follow-ups (2026-10-22)

- [x] Rotate every Front Office key, prod and dev; revoke the old ones (PRs #56–#59)
- [x] Write down the ideas for faster rotation (BACKLOG Group B #37)
- [ ] Later, if David picks it up: build the rotation script (BACKLOG Group B #37)
