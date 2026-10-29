# Prod setup — status as of 2026-06-03

Long handoff doc capturing where we are in standing up production
infrastructure for Avansa, written so a new Claude session can pick
this up cold without re-deriving context. Read this top-to-bottom
before doing anything else if you're resuming.

## What "prod" means here

- **Landing**: `https://avansa.ai` — Vercel project `avansa`, deploys
  from `web/landing/` on push to `main`.
- **Front Office (landing page + dashboard)**: `https://business.avansa.ai`
  — Vercel project `avansa-dashboard`, deploys from `web/app/` on push to
  `main`. Moved from `app.avansa.ai` on 2026-10-27 and from
  `frontoffice.avansa.ai` on 2026-10-28 (no redirects; mentions of the old
  addresses further down are history).
- **API**: `https://api.avansa.ai` — Railway service, deploys from
  `api/` on push to `main`.
- **Database**: Supabase Postgres.
- **Voice**: Vapi (assistant deployed via `POST /api/v1/agents/deploy`).
- **Auth**: Supabase JWT.
- **Workspace**: Google Workspace Business Starter on `avansa.ai`,
  super-admin `david@avansa.ai`.
- **GCP**: organization `avansa.ai` (ID `394421170105`), two projects
  parented under it — `avansa-ai-dev` and `avansa-ai-prod`.

## ✅ Completed in 2026-06-02 → 2026-06-03 sessions

### Code (committed and deployed unless noted)

- **Reschedule bug** (`ad874e5 fix the reschedule bug`):
  `reschedule_booking` and `cancel_booking` in
  `api/app/agents/tools/booking_tools.py` now fall back to the
  conversation's lead when the agent passes a `booking_id` as `lead_id`;
  `create_booking`'s success message no longer leaks the booking UUID
  (which is what made the agent confidently confuse the IDs). Regression
  tests added in `tests/agents/test_booking_tools.py`. See
  `tasks/lessons.md` L9 for the structural lesson.
- **Frontend base URL** (`b0558ed fix frontend base url`):
  `api/app/core/config.py` gained a `frontend_base_url` setting;
  `api/app/api/v1/integrations.py` replaced the hardcoded
  `http://localhost:3000` redirect after OAuth with a runtime
  `_frontend_settings_url()` helper. Set `FRONTEND_BASE_URL=https://app.avansa.ai`
  on Railway. Without this the prod OAuth callback would redirect to
  localhost.
- **Privacy + Terms pages** (`cbd7cc0 added privacy and terms pages`):
  created `web/landing/privacy.html` and `web/landing/terms.html`
  matching the landing site's styling. The Privacy Policy includes the
  full Limited Use Disclosure required by Google API Services User Data
  Policy. Footer updated to "Bellevue, WA". 120×120 logo PNG generated
  from `web/landing/avansa-icon.svg` for the OAuth consent screen
  upload (saved as `web/landing/avansa-icon-120.png` in the repo).
  Regenerate at any size via `python3 web/landing/render_icon.py 120`
  — NOT via `qlmanage`, which mis-renders SVGs (puts the tile at the
  SVG's content size into the top-left of the canvas and leaves the
  rest white). See L13 in `tasks/lessons.md`.
- **Bookings timezone fix** (`3a83b64 bookings: render times in business timezone on dashboard`):
  added `Booking.business` relationship + `business_timezone` property
  to `api/app/models/__init__.py`; surfaced on `BookingRead` schema;
  every booking endpoint now `selectinload(Booking.business)`. Dashboard
  bookings detail page (`web/app/app/bookings/[id]/page.tsx`) renders
  all timestamps in the business's tz, datetime-local inputs render in
  business tz, and the form action carries a hidden `tz` field +
  `naiveLocalToUTC` helper to convert the user's input back to UTC on
  save. Also fixed `bookings-table.tsx`.
- **All other dashboard pages timezone fix** (`385b12f fix dates`):
  same fix applied to `/inbox`, `/inbox/[id]`, `/leads`, `/leads/[id]`,
  `/followups`, and `/settings` (Voice Agent "Last synced"). Each
  Server Component now does
  `const [primary, business] = await Promise.all([sapi.getPrimary(), sapi.getBusiness().catch(() => null)])`
  and threads `business?.timezone ?? null` through every formatter as
  `tz`. Client Components receive `tz` as a prop. See L10 in
  `tasks/lessons.md` for the durable rule.
- **Vapi voice silence handling** (`01c464d voice agent to ask the
  customer again when it's silent, instead of just hanging up`):
  separate from prod setup but committed in this window.

### Infrastructure done by hand

- **Google Workspace** activated on `avansa.ai` (Business Starter,
  $7/user/mo). MX swapped from Namecheap Email Forwarding (`eforward*`)
  to the single-record `smtp.google.com` (priority 1). Namecheap
  Mail Settings dropdown was flipped from "Email Forwarding" to
  "Custom MX" — this is the toggle that owns whether the MX/SPF rows
  are auto-managed.
- **DNS records on `avansa.ai`** (Namecheap Advanced DNS):
  - MX: `1 smtp.google.com` (only MX)
  - SPF TXT @: `v=spf1 include:_spf.google.com ~all`
  - DMARC TXT `_dmarc`: `v=DMARC1; p=none; rua=mailto:david@avansa.ai`
  - DKIM TXT `google._domainkey`: ✅ present in DNS
  - Workspace verification TXT (`google-site-verification=…`): present
  - Search Console verification TXT: present (auto-verified because the
    Workspace verification credential covers `avansa.ai`)
- **Email aliases / Group** on Workspace:
  - `david@avansa.ai` (primary user, super-admin)
  - `info@avansa.ai` (alias on David)
  - `noreply@avansa.ai` (alias on David)
  - **`support@avansa.ai` — Google Group**, owner `david@avansa.ai`,
    "Who can post: External ✓ checked". This is required for OAuth
    consent screen User Support Email (which doesn't accept aliases).
- **2-Step Verification enforced** for the org. David's account has
  2SV configured (set up via `myaccount.google.com` before flipping
  enforcement on).
- **GCP org `avansa.ai`** auto-provisioned from Cloud Identity. Two
  projects under it:
  - **`avansa-ai-dev`**: External + Testing consent, app name
    "Avansa (dev)", scope `calendar.events`, OAuth Web client with
    redirect URI `http://localhost:8000/api/v1/integrations/google/callback`.
    Test users include `david@avansa.ai`, `dhslong@gmail.com`,
    `avansa.biz1@gmail.com`.
  - **`avansa-ai-prod`**: External + Testing consent, app name
    "Avansa", scope `calendar.events`, OAuth Web client with redirect
    URI `https://api.avansa.ai/api/v1/integrations/google/callback`.
    Privacy policy → `https://avansa.ai/privacy`, ToS →
    `https://avansa.ai/terms`, authorized domain `avansa.ai`. Logo NOT
    yet uploaded. Verification NOT yet submitted.
- **Railway prod env vars** set:
  ```
  GOOGLE_CLIENT_ID=<avansa-ai-prod web client id>
  GOOGLE_CLIENT_SECRET=<avansa-ai-prod web client secret>
  GOOGLE_REDIRECT_URI=https://api.avansa.ai/api/v1/integrations/google/callback
  FRONTEND_BASE_URL=https://app.avansa.ai
  WEBHOOK_URL=https://api.avansa.ai
  ```
- **End-to-end OAuth on prod confirmed**: signing in to `app.avansa.ai`
  → Settings → Integrations → Connect Google Calendar successfully
  round-trips through Google's consent (with the expected yellow
  "unverified app" Testing-mode banner), lands back at
  `app.avansa.ai/settings?tab=integrations&connected=1`, and the
  business shows the integration as connected. A test booking made via
  the chat widget actually wrote an event to `david@avansa.ai`'s
  Google Calendar.
- **Vercel build optimization attempted, abandoned.** Both projects'
  "Skip deployments when there are no changes to root directory"
  toggles are on, but the `avansa-dashboard` project still rebuilds on
  landing-only pushes. Conclusion was that Vercel's monorepo skip
  detection is unreliable here and the ~90s of wasted build minutes
  per push are not worth more debugging. Settings are left as-is
  (skip toggle on, Ignored Build Step automatic, "Include files outside
  root" disabled on `avansa-dashboard`).

## 🟢 2026-06-04 update — verification submitted

Items 1, 2, 3, 4, 5, and 6 from the original outstanding list are now
done. Net state at submit:

- ✅ **OpenAI credit added** (`#1`) — prod chat smoke test returns a
  real reply in ~2s, auto-recharge on the Personal org wallet.
- ✅ **DKIM Start Authentication clicked** (`#2`) — Workspace flipped
  through "Authenticating email with DKIM key".
- ✅ **Prod chat verified** (`#3`).
- ✅ **120×120 logo uploaded** (`#4`) — first attempt shipped a broken
  qlmanage render (tiny "A" in white box on the live consent screen);
  fixed in `91e81cf` via `web/landing/render_icon.py` (PIL-based, no
  external SVG rasterizer). See L13.
- ✅ **Demo video recorded + uploaded** (`#5`) — Unlisted on YouTube
  at `https://youtu.be/2JTLnbcMlK8` from `dhslong@gmail.com`'s default
  channel (Workspace gates YouTube as an Additional Service — see L15).
- ✅ **Disconnect bug fixed in flight** (committed during the
  verification push). The original `disconnect_google` endpoint deleted
  the local row but never called Google's revoke endpoint; Avansa
  stayed listed on `myaccount.google.com/permissions`. Demo video would
  have failed Limited Use review. Fixed in `db619ae` — see L14.
- ✅ **`avansa-ai-prod` published to Production** + **branding
  verified and published** + **data-access verification submitted**
  (`#6`) — Verification Center now shows *"Branding status: Your
  branding has been verified and is being shown to users"* and
  *"Data access status: Your app's data access is under review."*

**Timeline expectations from the submission acknowledgment screen:**
- First email from Trust & Safety team: **3-5 days** (so by
  ~2026-06-09).
- Full review: **4-6 weeks** (so approval by mid-July 2026 if no
  back-and-forth, longer if reviewers ask follow-ups).
- Watch `david@avansa.ai` for reviewer email. Reply quickly when it
  comes — turnaround on responses directly affects review time. Common
  asks: clarify scope justification, show timestamp X in the video,
  point at section Y of the privacy policy.

What changes for customers while review is pending: nothing visible —
*"Your last approved consent screen is still in use"* on the verification
page. New consents will show the *"Google hasn't verified this app"*
warning until approval (Advanced → Go to Avansa → continue). Mention
this in pilot onboarding emails so it isn't a surprise.

## ✅ 2026-06-11 update — OAuth verification APPROVED + email auth confirmed

Two milestones landed, both ahead of schedule.

### OAuth verification APPROVED (the last hard blocker)

Google's Trust & Safety team **approved** the data-access verification
for `avansa-ai-prod` (Project ID `avansa-ai-prod`, project number
`207572391861`), scope `.../auth/calendar.events`. Submitted 2026-06-04,
approved by 2026-06-11 — **~7 days, far faster than the 4-6 weeks the
acknowledgment screen quoted.** Confirmation arrived by email to the
project owner; status is also visible at
`console.cloud.google.com/auth/verification?project=avansa-ai-prod`.

What this changes, effective immediately:

- The yellow **"Google hasn't verified this app"** warning is gone for
  **all** Google accounts hitting the consent screen — no more
  Advanced → Go to Avansa (unsafe) click-through. Consent now shows clean
  Avansa branding.
- Step 8 below is **DONE**.
- The ⚠️ callout was removed from `docs/pilot-onboarding-email.md` (it
  became false — the warning no longer appears). Already-onboarded pilots
  should get the one-line follow-up noted in that file: *"Google finished
  verifying Avansa — you won't see that 'unverified app' warning anymore
  if you ever reconnect."*

Reminders from the approval email (do NOT regress these):

- Keep **Project Owner / Project Editor** accounts current in Cloud
  Console so future Google communications are received.
- Verification is **not inheritable** and is **per-scope + per-consent-
  config**. Any *new* scope, or any edit to the OAuth consent screen
  branding/config, **triggers a fresh verification submission**. So:
  don't casually re-touch the consent screen, and budget for a new review
  cycle if we ever add a scope (e.g. moving from `calendar.events` to a
  broader calendar or Gmail scope).

### Email authentication confirmed by first DMARC aggregate report

The first DMARC `rua` aggregate report (delivered to `david@avansa.ai`
from `noreply-dmarc-support@google.com`) covers activity on
**2026-06-09** and shows mail from `@avansa.ai` passing cleanly:

- `header_from: avansa.ai`, source IP `209.85.220.69` (a Google sending
  server — i.e. Workspace outbound).
- **DKIM: pass** (selector `google`, aligned to `avansa.ai`).
- **SPF: pass** (aligned to `avansa.ai`).
- `policy_evaluated` disposition: `none` (we publish `p=none`, monitor
  only — nothing was quarantined/rejected).

This is real-world confirmation that the DKIM "Start authentication"
step (#2) and the SPF/DMARC DNS records all work together with correct
alignment. Outbound `@avansa.ai` mail (booking confirmations, transactional
email when wired) should now land in inbox rather than spam.

- No action required — `p=none` is the right place to sit while volume is
  low. **Optional future hardening:** once we've watched a few weeks of
  reports with 100% pass and no legitimate sources failing, tighten DMARC
  from `p=none` → `p=quarantine` (and eventually `p=reject`) to actually
  block spoofed mail. Not blocking anything; revisit when sending volume
  grows.

## 🟡 2026-06-16 update — Toll-free SMS verification submitted (in review)

Stood up the **outbound SMS path** so the AI can text booking links to real
customers (`send_booking_link` in `booking_link` booking mode). Status: **submitted,
in carrier review.**

### What was submitted

- **Number:** `+18886188356` (toll-free, the shared Avansa SMS sender —
  `TWILIO_FROM_NUMBER` is already set to it in env).
- **Path chosen:** **toll-free verification as a Sole Proprietor** — *not* 10DLC.
  No EIN and no legal entity required; registered under David's legal name
  (`Hon Seng David Long`) with DBA `Avansa`. Toll-free also gives higher
  throughput than the 10DLC sole-prop brand for the same zero-entity effort, and
  we already owned the number.
- **Submitted:** 2026-06-16 via Twilio console → number → *Regulatory
  Information* tab. Twilio shows **"Verification in progress."**
- **Form values** (for re-submission if rejected): Website `https://avansa.ai/`;
  Business Type Sole Proprietor; DBA Avansa; Use case **Customer Care**; Opt-in
  type **Verbal**; Proof of consent `https://avansa.ai/privacy#sms`; Privacy
  `https://avansa.ai/privacy`; Terms `https://avansa.ai/terms`; sample message
  uses a real Google scheduling link; volume 1,000/mo; Help message filled.

### Supporting code/site changes (committed to landing)

- **`web/landing/privacy.html`** — added **Section 12 "Text messaging (SMS)
  program and consent"** with `id="sms"` anchor (verbal inbound-call opt-in,
  message types/frequency, "msg & data rates may apply", STOP/HELP, and the
  carrier-required *"No mobile information will be shared with third parties or
  affiliates for marketing or promotional purposes"* line). Added
  `scroll-margin-top: 90px` to `.page h2` so the `#sms` deep-link clears the
  sticky nav. This URL doubles as the "Proof of consent" — **no separate
  sms-consent page needed.**
- **`web/landing/privacy.html` + `terms.html`** — changed all "Avansa, **Inc.**"
  → "Avansa" (we're a sole proprietorship + DBA, not an incorporated entity;
  the "Inc." claim mismatched the toll-free form's Sole Proprietor registration
  and risked a reviewer kickback).
- **Twilio Messaging config** — "A message comes in" webhook pointed at
  `https://api.avansa.ai/api/v1/sms/inbound` (the STOP/START/HELP handler).
  ⚠️ verify there's **no trailing dot** and that `api.avansa.ai` is live before
  texting real customers.

### State while review is pending

- The number **cannot deliver** until approved — real sends return Twilio
  **error 30032** ("toll-free number not verified"). Keep any demos on **Tier 1**
  (no creds / logged-only) per `docs/SMS_AND_FOLLOWUPS_SETUP.md`.
- The red "verification required" banner on the Configure tab stays until
  *approved* — ignore it. **Do not click "Delete Verification"** (pulls it from
  the queue → start over).
- The **"add emergency address / $75 charge"** nag can be **ignored** — this is
  an outbound-SMS-only number; nothing dials 911 from it. The charge only applies
  to an actual 911 call placed from the number.
- Twilio trial **Verified Caller IDs** is a trial-only allowlist; customer
  numbers never auto-populate it and it becomes irrelevant once verified.

### Timeline + what to do on approval

- Toll-free review typically **a few days to ~2 weeks**. Status email goes to
  `david@avansa.ai`.
- On approval: place a real call, confirm the booking-link text lands, and check
  Twilio Messaging logs show `delivered` (no 30032). Ensure the inbound STOP
  webhook points at the stable prod URL (not the ngrok dev tunnel) before real
  customer traffic.

## ⏳ Outstanding to ship prod (remaining after 2026-06-04)

In rough priority order. Each item has the "why now" so the next
session can re-prioritize against fresh context.

### ~~1. Add OpenAI credit~~ — DONE 2026-06-04

### ~~2-6. Verification submission~~ — DONE 2026-06-04

Original step descriptions retained below for archaeology / future
reference. Skip ahead to step 7 for what's still live.

### 1. Add OpenAI credit to the Personal org — **CHAT IS DOWN UNTIL THIS HAPPENS**

The Avansa Personal OpenAI org is at `$0.00` with auto-recharge off.
Every chat request returns `429 insufficient_quota`. Both local dev
and prod fail with *"Sorry, I'm having trouble connecting"* on the
widget side. See `tasks/lessons.md` L11 for the structural reason
(billing is org-level, not project-level — the three project pages
showing `$0` are three lenses on the same `$0` org wallet).

Actions:
- `platform.openai.com` → Personal org → Billing → **Add credit
  balance** (start with $10 to confirm; raise once usage data is in).
- Same page → click **Setup auto recharge**, configure something like
  *"recharge $20 when balance drops below $5"*. Without auto-recharge,
  the chat goes dark again whenever the balance hits zero.
- Optional hygiene: use the **avansa-dev** project's API key in local
  `api/.env`, **avansa-prod** project's API key on Railway, and delete
  the key under "Default" project. Per-env attribution shows up in the
  OpenAI usage dashboard.

### 2. DKIM "Start authentication" in Workspace admin

DKIM TXT (`google._domainkey`) is in DNS as of 2026-06-02. Workspace
needs the human-clicked *"Start authentication"* button to finalize.
Google says wait 24–72h after Gmail activation before clicking — by
the next session that window is well past.

Actions:
- `admin.google.com` → Apps → Google Workspace → Gmail → Authenticate
  email → **Start authentication**.
- Status flips to "Authenticating email" → "Authenticating email with
  DKIM key" (green). Can take minutes to ~24h. No babysitting needed
  once kicked off.
- Without this, outbound mail from `@avansa.ai` (booking confirmations
  later, transactional email when wired) gets heavily filtered to
  Gmail / Outlook spam — SPF + DMARC are not enough.

### 3. Smoke-test prod chat once credit lands

After step 1, retry the chat widget on `app.avansa.ai`. Watch for
`{"event": "agent.chat_turn_complete", ...}` in the Railway API logs
on the next request. If anything other than the previously-seen 429
shows up, dig in — but the expected outcome is "works immediately,
no restart".

### 4. Upload the 120×120 logo to the prod consent screen

The OAuth consent screen for `avansa-ai-prod` has Privacy/ToS URLs
filled in but no logo. Google's verification reviewers compare the
consent-screen logo to the landing site logo; mismatched or missing
logos slow review.

Actions:
- `console.cloud.google.com` → project picker top bar must show
  **Avansa** (not Avansa Dev or My First Project).
- APIs & Services → OAuth consent screen → **Branding** → upload
  `web/landing/avansa-icon-120.png`. Regenerate at any size via
  `python3 web/landing/render_icon.py 120` if needed.

  **Do NOT use `qlmanage`** for this — it mis-renders SVGs (writes
  the tile at the SVG's content size into the top-left of the canvas
  and leaves the rest white). The first attempt at this used qlmanage
  and shipped a tiny "A" in an empty white square that David caught
  on the live consent screen. See `tasks/lessons.md` L13.

### 5. Record the OAuth verification demo video

Google's verification flow requires a screen-recorded walkthrough
(~2–3 min). Loom or QuickTime is fine. Must show:

- Landing page at `https://avansa.ai`
- Privacy policy at `https://avansa.ai/privacy` (reviewer wants to see
  the Limited Use Disclosure section)
- Terms at `https://avansa.ai/terms`
- Sign-in to dashboard at `https://app.avansa.ai`
- Settings → Integrations → Click **Connect Google Calendar**
- Google consent screen rendering with Avansa branding
- Approve consent, redirect back to settings
- Create a booking via chat widget — verify it appears on Google Calendar
- Settings → Integrations → **Disconnect Google Calendar** (showing the
  revocation path is required by Limited Use policy)
- Verify in `myaccount.google.com/permissions` that Avansa no longer
  has access

### 6. Publish to Production, *then* submit for OAuth verification

**Important:** the Verification Center is empty/disabled while the app
is in Testing publishing status. It will literally say *"Verification
is not required since your app is configured with a Testing publishing
status."* You cannot start the verification clock while in Testing —
the submission form does not exist on that screen. The gated test-user
list IS the trust mechanism in Testing mode; verification only kicks
in after you publish.

So the actual order is **Publish first → Verification Center wakes up
→ submit**. The original ordering in this runbook had this backwards
and was corrected in 2026-06-04. See `tasks/lessons.md` L12.

Once 4 and 5 are done:

- **Google Auth Platform → Audience → Publishing status → Publish app.**
  Confirm the dialog. App moves from Testing → In production. Verification
  Center now shows two status panels: Branding status (left) and Data
  access status (right). **The "Prepare for verification" link on the
  right is greyed out** with the message *"You need to verify and publish
  your branding before you can request for verification."* — so Google
  gates the data-access review behind branding verification first.
- **Branding verification (sub-step, ~instant + 7-day publish window)**:
  click **View branding**. Confirm every field is populated (and URL
  fields hit 200, per the cleanUrls fix in commit `936d4ba`):
  - App name: Avansa
  - User support email: `support@avansa.ai` (the Google Group, not an
    alias — Google rejects email aliases here)
  - App logo: `web/landing/avansa-icon-120.png`
  - Application home page: `https://avansa.ai`
  - Privacy policy: `https://avansa.ai/privacy` (200)
  - Terms of service: `https://avansa.ai/terms` (200)
  - Authorized domains: `avansa.ai`
  - Developer contact: `david@avansa.ai`

  Google auto-verifies the branding on Publish app (the runbook earlier
  said "typically days" — that was wrong; the check is automated and
  runs in seconds, the Branding page just immediately shows "Your
  branding has been verified"). What's NOT automatic is the second
  click: **the top-right Verification status panel shows a `Publish
  branding` button with a 7-day expiration warning.** Click it. Without
  that click the verified result decays and the whole branding sub-step
  has to run again. Publishing branding also un-greys "Prepare for
  verification" on the Verification Center page.
- **Data access verification (main step, 2-6 weeks)**: once branding is
  approved, the "Prepare for verification" link on Verification Center
  un-greys. Click through to the submission form:
  - Scope justification for `calendar.events` (1–2 sentences): describe
    why Avansa needs read/write on the owner's calendar (read availability
    to offer slots, write events when bookings are confirmed, patch on
    reschedule, delete on cancel — all on calendars the owner has
    explicitly granted access to).
  - Data usage justification: point reviewers at Section 2.3 + the
    Limited Use Disclosure callout in `web/landing/privacy.html`.
  - Upload demo video from step 5.
- Submit. Expect 2–6 weeks of back-and-forth. **Start this clock now**
  — the rest of prod setup can run in parallel.

**Tradeoff you're accepting by publishing now**: until verification
approves, every Google account hitting the consent screen sees the
*"Google hasn't verified this app"* warning (not just gated test users).
Users CAN still proceed via Advanced → Go to Avansa (unsafe) —
`calendar.events` is "sensitive" not "restricted" so it doesn't block —
but cosmetically it's the same scary screen test users saw, now shown
to everyone. Acceptable for B2B pilot rollout where you're hand-holding
onboarding anyway. Mention the warning in pilot onboarding emails.

### 7. Pilot onboarding email needs the "unverified-warning" callout

Originally this step said *"add pilot Google accounts as Test Users"* —
that mattered while the app was in Testing publishing state. Now that
the app is Published + under verification review, the Test Users list
is essentially moot (Test Users only had bypass behavior in Testing;
in Published-but-unverified mode, every Google account hitting the
consent screen sees the same warning regardless of whether they're
on the Test Users list).

What still matters: **pilots will see the *"Google hasn't verified
this app"* warning during consent, and need to know it's expected.**
Bake this into the onboarding email template:

> *"When you connect Google Calendar, you'll see a yellow 'Google
> hasn't verified this app' screen. Click **Advanced** → **Go to
> Avansa (unsafe)** to continue. We're currently going through
> Google's verification review (submitted 2026-06-04, typical
> turnaround 4-6 weeks); this warning will disappear automatically
> once review completes — no action from you needed at that point.
> Your data is handled per our Limited Use Disclosure at
> https://avansa.ai/privacy."*

**DONE 2026-06-05** — full template drafted at
`docs/pilot-onboarding-email.md` with this callout baked in, plus the
booking-off / owner-approval framing and post-approval follow-up notes.
Delete the ⚠️ callout from that file once verification approves.

### ~~8. After verification approves → "Unverified" warning disappears~~ — DONE 2026-06-11

**APPROVED 2026-06-11** (submitted 2026-06-04, ~7 days — no reviewer
back-and-forth needed). See the "2026-06-11 update" section near the top
of this doc for details. Net effect:

- ✅ Verification status in Verification Center shows approved for
  `calendar.events`.
- ✅ Yellow "Google hasn't verified this app" warning gone for all users.
- ⬜ **Remaining nicety:** send the one-line follow-up to already-onboarded
  pilots that they won't see the warning anymore (template line lives in
  `docs/pilot-onboarding-email.md`).

## Open questions / minor follow-ups (not blocking)

- The 7-item "Next in onboarding" checklist on `admin.google.com` —
  2SV done, support emails done. Remaining items (Workspace logo,
  email footer branding, mobile device management, "Separate business
  and personal emails" import) are optional polish; not blocking
  customer-facing work.
- `tasks/todo.md` still has a stale "Docs sync" task list from a prior
  session. Not blocking — we just paused that to chase prod setup.
- Vercel build optimization status: skip toggle is on but doesn't
  reliably fire for landing-only pushes. Accepted as-is; do not spend
  more time on it.

## How to verify everything's healthy in one pass

```bash
# DNS
dig MX avansa.ai +short                       # 1 smtp.google.com.
dig TXT avansa.ai +short                      # SPF + 2× google-site-verification
dig TXT _dmarc.avansa.ai +short               # DMARC string
dig TXT google._domainkey.avansa.ai +short    # long DKIM v=DKIM1; k=rsa; p=…

# Landing site
curl -sI https://avansa.ai/         | head -3   # 200
curl -sI https://avansa.ai/privacy  | head -3   # 200
curl -sI https://avansa.ai/terms    | head -3   # 200

# API health — route is GET-only /healthz (NOT /health, and NOT HEAD).
# `curl -I` sends HEAD → 405; `/health` → 404. Use a GET on /healthz:
curl -s https://api.avansa.ai/healthz 2>/dev/null   # {"status":"ok","db":"ok","env":"prod","version":"0.1.0"}

# Chat endpoint (will currently 500 due to OpenAI quota — see #1 above)
# After OpenAI credit lands, retry via the widget on app.avansa.ai
# and watch Railway logs for {"event": "agent.chat_turn_complete"}.

# Booking page renders in business tz now
# Visit https://app.avansa.ai/bookings/<id> and confirm "When" shows
# Pacific time (not 7-8h shifted to UTC).
```
