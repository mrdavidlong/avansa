# Lessons

Patterns to apply on subsequent turns. Append; don't rewrite.

---

## L1 — Don't invent third-party SaaS UI affordances

**Trigger:** instructing the user to click something in Vapi, Railway,
Supabase, Vercel, Namecheap, GCP Console, etc.

**Mistake to avoid:** asserting a control exists ("click the pencil/edit
icon next to the key") when the SaaS doesn't actually offer that control.
Specific instance: claimed Vapi private API keys have an edit icon — they
don't. Rows offer only reveal / copy / delete. Keys are immutable after
creation; changing settings requires delete + recreate.

**Rule:**

1. If the user has shown a screenshot of the relevant page, **only** name
   affordances visible in that screenshot.
2. If no screenshot is in hand and the answer hinges on a specific UI
   gesture, either:
   - Verify with the SaaS's current docs (WebFetch), or
   - Hedge: "Look for an edit affordance — usually a pencil icon; if there
     isn't one, tell me what you see and I'll adjust."
3. When proposing a workflow that depends on mutability of a SaaS object,
   call out the immutability assumption explicitly so the user can flag it
   early if wrong (e.g. "this assumes API keys can be edited in place").

---

## L2 — Don't recommend security hygiene without pricing the ops cost

**Trigger:** suggesting the user restrict a credential's scope (allowed
origins, allowed assistants, IP allowlists, OAuth scopes, IAM policies)
or rotate something on a schedule.

**Mistake to avoid:** treating "more locked down = better" as a default.
For a small team / early product, every constraint that's a function of
**which entities exist today** becomes routine churn the moment that set
changes. Specific instance: pushed restricting Vapi `Allowed Assistants`
to current dev IDs as the safe default, ignoring that (a) Vapi keys are
immutable, so every new business onboarded would trigger a key rotation,
and (b) onboarding is the happy path of the product, not a rare event.

**Rule:** before recommending a credential restriction, answer:

1. **How often does the restricted set change?** Every onboarding? Every
   deploy? Annually? If frequently, the restriction has a recurring cost,
   not a one-time cost.
2. **What's the alternative architecture** that gets the same isolation
   without churn? (Separate workspaces, separate accounts, separate
   projects often beat scoped credentials inside one workspace.)
3. **What's the actual threat being mitigated?** If the credential lives
   in a single secret store (Railway env, 1Password) and the only thing
   it can touch is your own resources, the marginal risk reduction may
   not justify ongoing rotation work.

Present both the hardening and the cost in the first recommendation —
don't make the user discover the ops cost by asking a follow-up question.

---

## L3 — Match model selection to surface, not to environment

**Trigger:** picking an LLM (model name, provider, parameters) for any
new or existing surface — voice assistant, chat agent, embeddings,
classifier, generation pipeline.

**Mistake to avoid:** treating model selection as a single environment-
wide knob ("use 4o everywhere" / "use mini everywhere") instead of a
per-surface decision. Different surfaces have opposite tradeoffs:

| Surface | Dominant pressure |
|---|---|
| Voice | First-token latency (felt every turn on a phone call). Short structured turns mean reasoning gap matters less. |
| Chat / agentic | Multi-step tool routing + state carry-over. Latency is invisible to a user reading streamed text. |
| Background batch (digests, summaries) | Throughput / cost. No human waiting per call. |
| Embeddings | Domain fit + dimensionality stability across migrations. |

**Specific instance:** initially argued real-customer voice should stay
on `gpt-4o` because of persona-drift risk on `gpt-4o-mini`. User
correctly pointed out the latency advantage (390ms vs 600ms first-token,
felt × dozens of turns per call) dominates the persona-coherence concern
for the voice surface. Flipped recommendation: voice → mini, chat → 4o.

**Rule:**

1. **Identify the dominant UX pressure on the surface in question** before
   recommending a model. "Is this real-time or read-later?" "Is the
   model picking tools or generating prose?"
2. **Don't conflate environments and surfaces.** "Production voice
   should be the better model" is wrong; the correct heuristic is
   "production voice should be the model whose tradeoffs match voice's
   pressures, same as dev voice — env doesn't change the tradeoff."
3. **Architect for independent tuning.** Settings named `*_model` that
   are shared across surfaces are a smell; split into `*_chat_model`,
   `*_voice_model`, `*_embedding_model` etc. so each surface can be
   tuned without ripple effects.

---

## L4 — `NEXT_PUBLIC_*` env vars only work in bundled frameworks

**Trigger:** any guidance about setting / updating Vercel env vars
prefixed with `NEXT_PUBLIC_` (or `VITE_`, `REACT_APP_`, etc.) for the
purpose of changing client-side runtime behavior.

**Mistake to avoid:** assuming Vercel "injects" `NEXT_PUBLIC_*` env
vars into the browser for any project type. It doesn't — the injection
is performed by the framework's bundler at build time (Next.js
`webpack`, Vite, CRA). A plain static HTML deployment on Vercel
(`"No framework detected"` in build logs) ships the HTML/JS unchanged;
`window.NEXT_PUBLIC_*` is always `undefined` in the browser, and any
`|| 'fallback'` reads silently use the fallback.

Specific instance: walked the user through updating Vercel env vars to
point the landing page at the prod Vapi org. The static `web/landing/`
deployment ignored them entirely — the four hardcoded UUID fallbacks in
the `<script>` tag are what shipped. My "cache wasn't disabled" diagnosis
was also wrong; the build log explicitly said cache was skipped.

**Rule:**

1. **Before recommending env-var edits**, check the deployment type:
   - Next.js / Vite / CRA / SvelteKit etc. → env vars work normally.
   - Static HTML (`"No framework detected"` in Vercel build log;
     repo has plain `.html` files and no `package.json` / framework
     config) → `NEXT_PUBLIC_*` does nothing.
2. **For static sites**, the canonical place to change runtime values
   is the source file itself (HTML / JS), not env vars. Or add an
   explicit build step (sed, envsubst, `@vercel/static-build` template
   substitution) that injects the values.
3. **Diagnose with curl before assuming a cache problem**. If the
   deployed HTML still contains the old literal value (not just an old
   build of a bundler), the env vars aren't reaching it — no amount of
   cache-busting will help.

---

## L5 — Idempotency checks must validate shape, not truthiness

**Trigger:** writing or modifying a "skip if already done" guard — in a
script, a runtime endpoint, or a migration. Anywhere a single field's
presence stands in for "this work was completed."

**Mistake to avoid:** treating a field as a binary "done / not done" flag
when its value actually encodes structure. The fix-it script reads the
field, sees something truthy, declares the work done, and silently
no-ops — even when the existing value is a stale placeholder of the
wrong shape (e.g. seed data, an aborted earlier run, a hand-edited
display string).

**Specific instance:** `provision_phones.py` and the matching
`POST /api/v1/agents/provision-phone` endpoint both gated on
`if settings.get("vapi_phone_number")`. The seed had planted display
strings like `"(206) 828 9680"` into that field as decoration. The
script saw a truthy value, skipped, and the marketing demo pages shipped
hardcoded numbers that routed nowhere. Wasted ~45 minutes diagnosing
"why is the script not provisioning?" before noticing the paired
`vapi_phone_number_id` was NULL — Vapi returns both together, so a
missing id was unambiguous proof the number had never been created
through us.

**Rule:**

1. **Find the structural invariant.** If the system that created the
   record always writes N fields together (id + secret, number + id,
   token + expires_at), the idempotency check must verify N, not 1.
   Truthiness of one field is just a hint; the *combination* is the
   ground truth.
2. **Distinguish "placeholder" from "in-flight" from "complete".** Seed
   data, partial writes, and committed writes all leave fields populated
   but mean different things. Reserve "I'm done, skip" for the explicit
   completed shape; everything else should re-attempt (or at least log
   loud and continue).
3. **Don't put display-formatted values where structured fields live.**
   If `foo_phone_number` is E.164 everywhere it's consumed, never write
   `"(206) 828 9680"` to it, even in seed/test data. Either leave the
   field unset (and let the UI render "not provisioned") or use the same
   canonical format the production writer uses. A field's *type* in
   practice is the union of every value written to it.
4. **When you ship the idempotency fix, also nuke the bad data.** A
   stricter check still skips rows that pass the strict check; if the
   bad rows happen to have both fields populated by coincidence, the
   bug recurs. SQL-clean the known-bad rows in the same commit as the
   guard tightening.
5. **Test the regression explicitly.** Add a test that pre-populates
   the stale-placeholder shape and asserts the work *was* performed
   (mock the external call and assert `route.called`). A test that only
   covers the happy path won't catch a future drift back to truthiness.

---

## L6 — `.gitignore` rules from language templates can silently exclude source

**Trigger:** copying a language-standard `.gitignore` (Python, Node, etc.) into
a repo, especially a monorepo where one language's "build artifact" name
collides with another language's "source code" name.

**Mistake to avoid:** assuming a `.gitignore` rule from a well-known template
only matches what the template intended. `lib/` from Python's gitignore
matches `web/app/lib/` (TypeScript source) just as readily as `api/build/lib/`
(Python build artifact). The author of the rule thought "Python build dir";
the rule itself says "any directory named lib anywhere."

**Specific instance:** root `.gitignore` line 29 had a bare `lib/` rule from
the standard Python template. The dashboard's source code at `web/app/lib/`
(`api.ts`, `supabase.ts`, etc.) was silently never committed for weeks.
Local dev worked because files were on disk; first Vercel deploy crashed
with `Module not found: Can't resolve '@/lib/supabase'` because GitHub
never received them. ~30 min of debugging before noticing
`git ls-files web/app/lib/` returned zero rows.

**Rule:**

1. **Anchor language-template rules to where that language actually lives.**
   Change `lib/` to `api/lib/` or `/lib/` (the leading slash anchors to repo
   root). Same for `build/`, `dist/`, `target/`, `out/` — any generic name
   that another language might use as source.
2. **Before committing a `.gitignore`, list what it would exclude.** Run
   `git check-ignore -v <paths>` against your source tree, or
   `find . -type d -name <pattern>` to see how broad each rule actually is.
   Add `!path/to/keep/` negations for any false positives — or anchor the
   rule narrower.
3. **First deploy is a free `.gitignore` audit.** If a build fails with
   "module not found" or "file not found" on a path that exists locally,
   the first hypothesis should be "is this committed?" — verifiable in
   one command: `git ls-files <path>`. Catches false-positive ignores
   before assuming bundler/cache/path-alias bugs.

---

## L7 — Vercel framework auto-detection can silently fail; pin it in `vercel.json`

**Trigger:** any new Vercel project for a real app — especially Next.js,
SvelteKit, Nuxt, Astro, anything where the build output is framework-aware.

**Mistake to avoid:** trusting Vercel's framework auto-detection because
the dashboard says "Framework Preset: Next.js" or because the build log
prints "▲ Next.js 14.2.15". Auto-detection populates *some* state from
filesystem inspection (so the dropdown looks right and Next is invoked
during build), but other Vercel routing primitives can quietly disagree
— resulting in a build that completes with Status Ready, has all routes
in `routes-manifest.json`, yet serves 404 on every URL at runtime.

**Specific instance:** dashboard built successfully on Vercel (Status:
Ready, all 13 routes in build log, `routes-manifest.json` matched local
build), but every URL returned 404 NOT_FOUND including the production
alias and the deployment-specific URL even when SSO-authenticated.
Tried: cache invalidation, no-cache rebuilds, deleting and recreating
the entire Vercel project from scratch. Same 404 on every URL.

Fix: committed `web/app/vercel.json` with explicit `framework: nextjs`
plus `buildCommand`, `installCommand`, `outputDirectory`. Next deploy
worked immediately — `HTTP/2 200` with `x-matched-path: /login` and
`x-powered-by: Next.js`. Roughly **3 hours of debugging** between first
deploy and this fix, including a full delete-and-recreate cycle.

**Rule:**

1. **For any non-trivial Vercel project, commit `vercel.json` on day one.**
   Cost: 7 lines of JSON. Benefit: removes one entire class of "deploy
   succeeded but serves wrong" failure modes.

   ```json
   {
     "$schema": "https://openapi.vercel.sh/vercel.json",
     "framework": "nextjs",
     "buildCommand": "pnpm build",
     "installCommand": "pnpm install --frozen-lockfile",
     "outputDirectory": ".next"
   }
   ```

2. **When a deploy looks correct but serves wrong**, don't iterate on the
   project state (delete/recreate, clear cache, redeploy without cache).
   Each cycle costs minutes and the underlying issue persists. Jump
   straight to pinning framework + commands explicitly.

3. **Trust runtime behavior over UI status.** "Status: Ready" + "Framework
   Preset: Next.js" + a clean build log are necessary but not sufficient
   conditions for a working deployment. The diagnostic that matters is
   `curl -I https://...` returning 200 + `x-matched-path` + `x-powered-by`.

---

## L8 — Cookies are per-origin; a new domain is a fresh client state

**Trigger:** adding a custom domain (or any new origin) to an app whose
behavior depends on cookies set by the client. Common case: a Vercel
project gains `app.example.com` on top of the existing
`<project>.vercel.app` URL.

**Mistake to avoid:** treating "I tested it on the `.vercel.app` URL" as
evidence the custom domain will work. Cookies are scoped per-origin —
`app.example.com` and `<project>.vercel.app` share **zero** cookies, the
same way `example.com` and `example.org` would. Any cookie-dependent
behavior on the new origin is running with an empty cookie jar until the
user has been on that exact host long enough for the app to populate it.

This cuts two ways:

- **False negatives**: a bug on the new origin can be invisible on the
  old one because the latter has a "good" cookie set from months ago
  that the user can't recreate by signing in fresh today.
- **False positives**: a bug masked by a stale cookie on the old origin
  can suddenly surface on the new one because no such cookie exists yet.

**Specific instance:** `BusinessSwitcher.tsx:33-35` unconditionally wrote
`avansa_acting_biz` on every page load for every user. The backend
(`api/app/core/auth.py:266-269`) 403s the resulting
`X-Avansa-Acting-Business-Id` header for non-admins. On
`avansa-dashboard.vercel.app` this worked because the user's cookie pre-
dated the change (or was cleared at some forgotten point); on the new
`app.avansa.ai` origin the fresh sign-in immediately set the bad cookie
and every `/leads`, `/inbox`, `/bookings`, `/followups` 403'd. The two
domains served visibly different data while running identical code.

**Rule:**

1. **Test cookie-dependent paths in a fresh incognito window on the actual
   target origin** — not on a deployment-specific URL or a sibling alias.
   "Works on `vercel.app`" is insufficient evidence for "works on
   `app.<custom>`."
2. **Any code that writes a cookie must be safe to run with that cookie
   absent.** If `writeCookie(role-X-only-value)` is called for users who
   are not role X, the cookie itself becomes a footgun the moment the
   user lands on a clean origin. Gate the write on the role check, not
   on the existing-cookie check.
3. **Make cookie-related fixes self-healing.** When fixing a "shouldn't
   have been set" cookie, also clear any stale value on first load by
   non-eligible users — otherwise every currently-broken session stays
   broken until the user manually empties DevTools. Adds one line, saves
   every existing user a support ticket.
4. **When diagnosing "site A works, site B doesn't" with shared code,
   open DevTools → Application → Cookies on both before debugging
   anything else.** A side-by-side cookie diff localizes the cause in
   under 30 seconds and would have skipped most of an hour of build-
   cache and framework-detection rabbit-holing for this exact bug.

---

## L9 — Never hand the LLM a UUID it might pass back as a different ID

**Trigger:** designing a tool's success return string for an LLM agent
that operates on multiple related entity types in the same conversation
(lead → booking, order → shipment, ticket → comment, etc.).

**Mistake to avoid:** quoting a freshly-created entity's UUID in the
tool's return string when the agent has no need to reference that entity
by ID later. The agent's next-turn context contains that UUID under a
plausible-sounding label, and on a later tool call requiring a different
entity ID, the model will reach for the most-recent UUID it has seen.

**Specific instance:** `create_booking` returned
`"Booking confirmed (ID: <booking_uuid>). …"`. Two turns later, on a
reschedule request, gpt-4o called `reschedule_booking(lead_id=<booking_uuid>, …)`.
The booking_uuid is a valid UUID but does not match any lead, so
`_active_booking_for_lead` returned None and the tool bailed with
*"no active booking found"*. The customer-visible result: *"It seems
there was an issue with rescheduling your appointment."*

The deeper symptom is structural: `create_booking` already had a
`conversation_lead_id != lead_id` mismatch fallback exactly because
this confusion was anticipated for its own arguments; the sibling tools
`reschedule_booking` and `cancel_booking` did not. The leak in
`create_booking`'s return string is what made the agent confidently
reach for the wrong UUID; the missing fallback in the sibling tools
is what turned the bad call into a hard failure.

**Rule:**

1. **Strip surfaced UUIDs from tool return strings unless the agent
   demonstrably needs that ID to call a downstream tool.** Internal
   identifiers belong in `tool_logs` and structured log lines, not in
   the assistant's working context.
2. **When tool A creates X for lead L, and tool B mutates X by L's ID,
   tool B must tolerate the agent passing X's ID instead of L's.**
   Re-derive from the conversation, don't error out. The cost of one
   extra DB read on the rare mismatched call is much smaller than the
   cost of a failed reschedule (which surfaces as a generic
   "let me check with the team" handoff and breaks customer trust).
3. **When adding a new conversation-scoped tool, audit the other tools
   in the same module for the same defensive pattern.** Mismatch
   fallback is a per-module invariant, not a per-tool one. Diff every
   `if not _re.fullmatch(_UUID_RE, ...)` block side-by-side after any
   change.
4. **In production logs, the absence of a `tool_name.error` line for a
   tool whose "I bailed early" branch doesn't write to `tool_logs` is
   itself a signal.** Make every early-return branch write a structured
   tool_log entry so the same investigation doesn't have to reconstruct
   "did the tool run at all?" from sqlalchemy traces.

---

## L10 — `toLocaleString` without a `timeZone` is a hidden Vercel-vs-localhost bug

**Trigger:** rendering any timestamp in the dashboard via
`new Date(iso).toLocaleString(...)`, `.toLocaleDateString(...)`, or
`.toLocaleTimeString(...)`. Especially in a Server Component (any
`page.tsx` under `web/app/app/` that isn't marked `"use client"`).

**Mistake to avoid:** omitting the `timeZone` option in the formatter's
options object. Without it the call resolves against the *runtime's*
timezone — which on a Mac dev box is whatever the developer is in
(usually correct by luck), but in a Vercel serverless container is **UTC**.
The dev sees the right time locally, ships to prod, and every timestamp
silently jumps 7–8 hours.

**Specific instance:** a 2:00 PM Pacific booking (`21:00 UTC` in the DB)
rendered on `app.avansa.ai/bookings/<id>` as `9:00 PM` in both the "When"
field and the datetime-local input on the edit form. Worked perfectly
on `localhost`. Confirmed by reading the source: `formatBookingRange`
called `s.toLocaleDateString("en-US", { weekday, month, day })` —
options object had no `timeZone`. Vercel ran the Server Component in
UTC, formatted `21:00 UTC` with UTC as the assumed wall clock, produced
"9:00 PM".

The bug compounded in the edit form: `toDatetimeLocal` rendered the
input via `getHours()` (also server timezone — UTC), so the input
displayed the wrong hour; the form action then `new Date(startRaw).toISOString()`-ed
the user's input *also* interpreting the naive string as UTC. Net
result: any user "correcting" the displayed time saved an even more
wrong UTC value than the one they were trying to fix.

The same root cause hit `/inbox`, `/inbox/[id]`, `/leads`,
`/leads/[id]`, `/followups`, and `/settings` (Voice Agent "Last synced")
— every page that displayed a timestamp.

**Rule:**

1. **Every `toLocaleString` family call in the dashboard codebase must
   pass an explicit `timeZone` option.** No exceptions. The "browser
   tz fallback by default" behavior is fine for a fully-client SPA
   but actively wrong for a Next.js app with Server Components,
   because the same formatter call renders differently depending on
   where the render happened — invisible coupling that breaks at deploy
   time, not at edit time.
2. **Source the timezone from `businesses.timezone`, not the browser
   and not the server clock.** The business's IANA tz string (e.g.
   `America/Los_Angeles`) is the canonical render zone — the owner
   wants to see times in *their business's* local time even when
   they're checking the dashboard from vacation in Hawaii.
3. **For Server Component pages: load `business` once per render
   alongside the page's primary data**, e.g.
   `const [data, business] = await Promise.all([sapi.getPrimary(), sapi.getBusiness().catch(() => null)])`,
   and thread `business?.timezone ?? null` as `tz` into every formatter.
   For Client Components: receive `tz` as a prop from the parent Server
   Component; do not reach for browser tz as a fallback (it'll look
   right locally and wrong on prod).
4. **For `datetime-local` inputs, the rendered value AND the form-action
   parse path both need to be timezone-aware.** Render the input value
   in the business tz using `Intl.DateTimeFormat("en-CA", { timeZone, ... }).formatToParts`,
   carry the tz into the server action via a hidden `<input name="tz">`,
   and convert the submitted naive string back to UTC using the
   `pretendUTC ± offset` trick (see
   `naiveLocalToUTC` in `web/app/app/bookings/[id]/page.tsx`). Failing to
   do this on either leg silently corrupts data on every edit.
5. **When adding any new dashboard page that displays a timestamp,
   `grep -rn "toLocaleString\|toLocaleDateString\|toLocaleTimeString"
   --include="*.tsx" --include="*.ts" web/app` should show every match
   paired with a `timeZone:` option in its options object.** This is a
   per-codebase invariant; check it on any PR that touches date display.

---

## L11 — OpenAI billing is per-organization; projects are tagging, not silos

**Trigger:** debugging an opaque `429 insufficient_quota` from
`api.openai.com/v1/chat/completions` while staring at multiple OpenAI
"projects" each showing `$0.00`, and reaching for "add credit to each
project separately" as the fix.

**Mistake to avoid:** thinking the OpenAI "project" concept is a billing
boundary. It is not. Projects scope **API keys** and **usage analytics**;
the **credit balance / quota / payment method** all live at the
**organization** level. Three project pages each showing `$0.00` are
three lenses on the same single `$0` wallet.

**Specific instance:** the Avansa Personal OpenAI org had three projects
(Default, avansa-dev, avansa-prod), all showing `$0.00` credit. Both
local dev and the deployed prod backend were failing with
`openai.RateLimitError: insufficient_quota`. The visible symptom in the
chat widget was a generic *"Sorry, I'm having trouble connecting. Please
try again."* — masking the actual quota error two layers down in
`run_chat_turn.error` in `api/app/agents/graph.py:229`.

The fix took 30 seconds once diagnosed: add credit *once* to the
Personal organization. Both environments started working immediately
on the next request — OpenAI re-checks balance per call, no restart
required.

**Rule:**

1. **When `insufficient_quota` shows up, look at the organization
   balance, not the project page you happened to open.** Project pages
   show the same number — the misleading thing is that the URL bar
   makes them look like distinct billing pages. The "auto recharge is
   off" warning banner is the actual signal.
2. **Always enable auto-recharge on prod OpenAI orgs.** $0 balance →
   429 → the chat agent fails closed to a generic "having trouble
   connecting" customer message. That failure mode has no observability
   path from the customer's side — they just see broken AI. Set
   *"recharge $X when balance drops below $Y"* with X large enough to
   cover at least a week of normal usage at projected peak load.
3. **Use a separate API key per environment, drawn from the matching
   project.** Local `.env` → key from `avansa-dev` project; Railway
   prod → key from `avansa-prod` project. Cost attribution shows up in
   the OpenAI usage dashboard sliced by project. Leaked dev keys only
   blow up local dev. Single shared org wallet, isolated keys per env.
4. **Surface the underlying error code in the dashboard / chat
   transcript metadata, not just a generic "having trouble".** A
   2-second triage of the chat error would have been "saw 429, checked
   balance, added credit" instead of "chat is broken, why, dig through
   server logs". Distinguish quota errors from network errors from
   auth errors when logging the upstream LLM call so future-you can
   recognize the same symptom in 30 seconds.

---

## L12 — Google OAuth verification requires Publish *first*; Testing mode has no submission form

**Trigger:** writing a runbook, walkthrough, or pilot-onboarding plan
that involves Google's OAuth verification flow for an app with sensitive
or restricted scopes (Calendar, Gmail, Drive, etc.). Anywhere the
sequence "submit for verification, then publish later" appears.

**Mistake to avoid:** treating "submit for verification" as something
you do while still in Testing publishing status, with "publish to
production" as a later step that flips the switch *after* approval.
Google's flow is the inverse. The Verification Center is empty/disabled
while the app is in Testing — it literally renders the banner
*"Verification is not required since your app is configured with a
Testing publishing status."* The submission form does not exist on that
screen. Publishing to Production is what activates the verification
requirement, which is what causes the submission form to appear.

**Specific instance:** `tasks/prod-setup-status.md` originally listed
the order as #6 "Submit for verification" → #7 "Add pilot test users" →
#8 "After verification approves, Publish to Production." David opened
Verification Center to do step #6, hit the *"not required in Testing"*
banner, sent the screenshot back, and the runbook had to be reordered.
Reading Google's docs would have caught this in 60 seconds; I drafted
the sequence from a model of "stricter side first, public side later"
that doesn't match how Google gates the form.

The deeper structural fact: in Testing mode the gated test-user list IS
the trust mechanism — Google's reasoning is "the audience is already
allowlisted by the developer, no need to verify." Verification only
becomes relevant once the audience is unbounded, i.e. after Publish.

**Rule:**

1. **For Google OAuth + sensitive/restricted scopes, the canonical
   sequence is: complete branding (logo + privacy + ToS URLs) →
   record demo video → Publish to Production → Verification Center
   surfaces submission form → submit → 2-6 week review.** Publish is
   the *prerequisite* to verification, not the reward for verification
   approval. Any runbook that has the steps in the other order is wrong.

2. **State the tradeoff publishing imposes**: until verification
   approves, every Google account hitting the consent screen sees the
   "Google hasn't verified this app" warning — not just gated test
   users. Users CAN still proceed (sensitive scopes don't block, only
   restricted scopes do), but the warning is on every consent. Pilot
   onboarding emails need to mention this so customers aren't surprised.
   Don't bury this tradeoff at the bottom of a step — it's the cost of
   starting the clock at all.

3. **Before drafting third-party SaaS workflows that depend on
   ordering, sanity-check by reading the relevant console screen's
   docs link or the SaaS's official walkthrough.** I have L1 already
   for "don't invent UI affordances"; this is the temporal-ordering
   cousin: don't invent step ordering either. Cost is a 30-second
   WebFetch; benefit is not making the user the integration tester for
   my runbook.

4. **When the user surfaces a screenshot proving the runbook is wrong,
   fix the runbook in the same turn as answering the question.** The
   immediate question gets answered with the corrected steps, AND the
   source-of-truth doc gets edited, AND a lesson gets written. Three
   actions, one turn. Otherwise the next session re-reads the wrong
   runbook and makes the same mistake.

---

## L13 — `qlmanage` is not an SVG rasterizer; verify pixels before shipping a generated logo

**Trigger:** generating any image asset (favicon, OAuth consent screen
logo, README badge, share-card thumbnail) from an SVG source on macOS,
and being tempted to use `qlmanage -t -s <size> -o <dir> <svg>` because
it's the built-in thumbnailer and doesn't require installing anything.

**Mistake to avoid:** treating `qlmanage` as an SVG-to-PNG converter.
It's not — it's macOS's *Quick Look thumbnail generator*. For raster
sources (.jpg, .png, .heic, .mov) it produces correct downscaled
thumbnails, but for SVG it has a longstanding bug: it reads the SVG's
declared `width`/`height` attributes as **literal output-pixel
dimensions** and pastes the result into the top-left of a `-s` sized
canvas, leaving the rest filled with the rasterizer's default (white,
opaque). The `viewBox` and CSS-style scaling are ignored.

So `<svg width="64" height="64" viewBox="0 0 64 64">` rendered with
`qlmanage -t -s 120` produces a 120×120 PNG with a 64×64 SVG tile in
the top-left and 56px of opaque-white fill on the right and bottom.

**Specific instance:** `web/landing/avansa-icon-120.png` was generated
this way and uploaded to the `avansa-ai-prod` OAuth consent screen.
End-to-end "smoke" looked fine (PNG is 120×120, file exists, upload
accepted). Then David hit a live OAuth flow during the verification
push and screenshotted the Google consent screen showing a tiny "A" in
the upper-left of an empty white square. The runbook also told future
sessions to "regenerate via qlmanage" — perpetuating the bug.

Fix: a 55-line Python script (`web/landing/render_icon.py`) that draws
the same shapes with PIL's `rounded_rectangle` + two `polygon` calls,
scaling by `size/64`. Coordinates lifted verbatim from the SVG paths.
Re-generated at 120×120 + pixel-sampled all four corners + the A-stem
+ the crossbar cutout before re-uploading.

**Rule:**

1. **Don't use `qlmanage` to rasterize SVGs.** Period. Use one of:
   - A real SVG rasterizer: `rsvg-convert` (`brew install librsvg`),
     Inkscape (`inkscape -w <px> -h <px> input.svg -o output.png`),
     or ImageMagick with the rsvg delegate.
   - A repo-checked-in renderer (as this fix did) — better when the
     icon is simple, no system deps, and the script doubles as
     documentation of the icon's geometry. `web/landing/render_icon.py`
     is the template; copy the pattern for similar one-off icons.
2. **Pixel-sample any generated image asset before shipping.** Sample
   at least: the four corners, the center, and one point of each
   distinct expected color. A 10-line PIL script catches "tile in the
   top-left of an empty canvas" / "transparent where opaque expected"
   / "color drift after compositing" in under a second; eyeballing the
   PNG thumbnail in Finder does not. The cost is one Bash call; the
   savings is not learning about the bug from the customer-facing surface.
3. **When a generated asset goes wrong, fix the regen instructions in
   the same commit as the asset.** The runbook had told future-Claude
   to use the broken qlmanage command — if we'd shipped the new PNG
   without updating the regen line, the next person regenerating
   (different size, design tweak, anything) would re-ship the bug.
   Generated artifacts and the recipe that produced them are one unit.
4. **For any image asset that's customer-facing or appears in a
   third-party flow you don't control (OAuth consent, app store
   listing, social-share preview), check the rendered output IN that
   destination surface, not just locally.** macOS Preview happily
   displayed the broken PNG as "a 120×120 image with an A and white
   background" — visually plausible, semantically wrong. The
   consent-screen surface was the first place the bug was obvious.

---

## L14 — "Disconnect" on a third-party integration must revoke at the third party, not just delete the local row

**Trigger:** building or reviewing a UI control labeled
*"Disconnect"*, *"Revoke"*, *"Unlink"*, *"Sign out of <provider>"*
for any third-party integration the user explicitly granted (OAuth,
API key paste, webhook subscription). Anywhere the customer's mental
model is *"this app no longer has access to my X account."*

**Mistake to avoid:** treating Disconnect as a database operation
("delete the Integration row, stop the local sync job, done") rather
than a contract with the third party ("the customer revoked us; tell
the third party so the customer's view of who has access stays
accurate"). The visible-from-the-customer signal of correctness is
that the third party's "Apps with access" page no longer lists you —
not that your dashboard says "not connected."

**Specific instance:** `disconnect_google()` in
`api/app/api/v1/integrations.py` deleted the `Integration` row, stopped
the GCal push subscription, and re-labeled the integration's bookings
back to native — but never POSTed to `https://oauth2.googleapis.com/revoke`.
Avansa stayed listed under `myaccount.google.com/permissions` with
`calendar.events` scope intact. David caught this during the OAuth
verification push when the demo-video shot list asked for a revocation
demonstration; if it had gone undiscovered the demo would have shown
"Disconnect → check Google permissions → Avansa still listed,"
which Google's reviewers would have rejected outright under Limited
Use Disclosure rules.

The deeper structural fact: **OAuth integrations have asymmetric
implementation cost**. The connect side is one OAuth flow that ends
with a successful callback — easy to test end-to-end, easy to forget
nothing. The disconnect side is two halves (your DB + the third
party's grant store) and one of them lives behind a UI the customer
checks under exactly the conditions where they no longer trust you.
The disconnect side has to be designed deliberately to match the
connect side's surface area.

**Rule:**

1. **For every integration with a "connect" action, the matching
   "disconnect" must include a real revoke call to the provider, not
   just local state cleanup.**
   - OAuth 2.0: POST the refresh_token (preferred — cascades to access
     tokens) to the provider's RFC 7009 revocation endpoint (Google:
     `oauth2.googleapis.com/revoke`; Microsoft: forced via Graph
     `oauth2/v2.0/logout` + admin policies; etc.).
   - API key paste: there is usually no programmatic revoke path; tell
     the customer in the disconnect confirmation copy: *"You should
     also rotate this key in <provider> to fully revoke our access."*
     Don't pretend deleting it locally is sufficient — it isn't.
   - Webhook subscriptions: separately stop the subscription on the
     provider (`channels.stop` on Google, equivalent on Stripe etc.)
     so they stop sending us events for a connection we no longer
     have credentials for.

2. **Best-effort, not blocking.** The revoke call may fail (network,
   already-invalid token, provider downtime). Local disconnect must
   still complete — the customer's intent is satisfied locally
   regardless, and forcing them to retry because of a transient third-
   party blip is worse UX than a stale row in their permissions page
   that they can clean up by hand. Pattern:
   ```python
   try:
       await _revoke_at_provider(integration)
   except ProviderError as e:
       log.warning("...network_error...")  # log loud, don't raise
   # always continue to local cleanup
   ```
   Treat *already-revoked* responses (e.g. 400 invalid_token) as
   success — same end-state we wanted.

3. **Test the wire-level behavior, not just the row delete.** It's
   trivial to write a passing test that asserts "row removed after
   DELETE" and miss that the integration code never called the
   provider. The regression-proof test mocks the HTTP client and
   asserts both *that* a POST went out and *which* URL it went to and
   *what* token it carried (see `test_api_integrations.py::test_disconnect_revokes_oauth_grant_at_google`).

4. **For any Limited-Use-Disclosure / privacy-regulated integration,
   verify the disconnect flow end-to-end in the third party's UI
   before declaring the connect feature complete.** Loop:
   *connect → check provider lists us → disconnect → check provider no
   longer lists us*. Half of that loop is invisible in our own
   product. Skipping it costs verification rejection (Google), app
   store removal (Apple/Google), regulator findings (GDPR/CCPA).
   Build it into the integration's manual QA checklist on day one,
   not after a verification reviewer flags it.

---

## L15 — A Google Workspace account ≠ access to every Google service; check admin gating before recommending "use the branded account"

**Trigger:** recommending the user perform a task from their
`@<custom-domain>` Workspace account instead of their personal
`@gmail.com` account "for brand consistency" — uploading to YouTube,
publishing a blog, posting to Google Business Profile, using Google
Voice, etc.

**Mistake to avoid:** assuming a fresh Workspace account has the same
service surface area as a consumer Google account. It doesn't.
Workspace splits services into **Core** (Gmail, Calendar, Drive,
Meet — on by default) and **Additional** (YouTube, Maps, Photos,
Voice, Search Console, Pay, etc. — **off by default**). Even after
the admin enables an Additional Service, individual users typically
need to sign out + back in, and Google's docs say propagation can
take up to 24h. So a recommendation that looks like "30 seconds to
upload from the branded account" can turn into "spend an hour on
admin.google.com → wait until tomorrow → retry."

For a small team where the user IS the Workspace admin, this is
just a self-service speed bump. But if the user is mid-deadline (e.g.
trying to start an OAuth verification clock), bouncing them into an
admin-console detour is a worse failure mode than just suggesting the
personal account from the start.

**Specific instance:** I told David to upload the OAuth verification
demo video from `david@avansa.ai` (Workspace) "for brand consistency."
First click hit `youtube.com/oops` with *"This account is not yet
eligible to use YouTube. Read https://support.google.com/a/answer/9000768
for more information."* — that doc is exactly the "enable Additional
Services in admin console" page. The 24h-propagation tax was about to
land in the middle of the verification push.

The brand-consistency argument also turned out to be vapor in context:
the video is **Unlisted**, so the only audience is the Google
verification reviewer, who watches the OAuth flow and doesn't look at
the hosting channel's name. The benefit I was optimizing for didn't
exist for this surface. The cost of the recommendation (Workspace
admin friction) did.

**Rule:**

1. **Before recommending "use your branded/business account" for any
   Google service that isn't Gmail or Calendar, check whether it's a
   Core or Additional Service in Workspace.** The list of Additional
   Services with default-off gating is in Google's
   [Workspace admin docs](https://support.google.com/a/answer/181865).
   If the answer is "Additional," lead with the personal-account
   recommendation and treat the branded-account path as an
   "if-you-have-time" follow-up.

2. **Match the recommendation to the audience of the artifact, not
   to a brand-consistency reflex.**
   - Public-facing surface (landing page, podcast feed, marketing
     YouTube channel) → branded account, accept the setup cost.
   - Private/reviewer-facing surface (Unlisted demo videos, internal
     status dashboards, support-ticket attachments) → personal
     account is fine and ships faster.
   - Long-lived business asset that needs survivor-friendly
     ownership (the official Avansa YouTube channel for product
     videos, eventually) → branded account, plan the migration.
   The earlier defaults of "always pick the branded one" treats every
   asset like the public one. Calibrate per surface.

3. **When a "use the branded account" recommendation fails for
   admin-gating reasons, suggest the personal-account fallback in
   the same turn, not the admin-console deep dive.** The user can
   always migrate later. Don't force them through a 24h propagation
   wait inside a different time-sensitive task.

4. **The "Additional Services" gotcha pattern is the same shape as
   L1 (don't invent UI affordances) and L12 (don't invent workflow
   ordering): assumptions about SaaS that I didn't verify. L1 is
   *"does this button exist?"*, L12 is *"does this step go in this
   order?"*, L15 is *"is this service even reachable from this
   account?"* — all three are 30-second checks (WebFetch or the
   user's screenshot) and all three are debt-cards when skipped.

---

## L16 — After adding an Alembic migration, apply it to the running dev DB before declaring done

**Trigger:** adding a column/table to an ORM model + a new migration,
while a dev server (`make dev`) is running against the real Postgres.

**Mistake to avoid:** committing the migration but never running
`alembic upgrade head` (`make migrate`). The reloaded app uses the new
model (e.g. `SELECT ... bookings.meeting_url`) against the old schema,
so every query on that table 500s. Symptom was a blank Overview
dashboard (bookings query failed) while Leads/Inbox still worked
(they don't touch the changed table). Backend pytest passed because the
test suite builds its SQLite schema from the models via
`Base.metadata.create_all`, so it never exercises the migration gap.

**Rule:**

1. Adding a migration isn't complete until `make migrate` has run against
   the dev DB and `alembic current` == `alembic heads`.
2. "Run tests" for a schema change includes hitting the actual running app
   (curl the endpoint that touches the changed table), not just pytest —
   the SQLite test harness bypasses migrations.
3. If only *some* dashboard tiles are empty, suspect a 500 on one
   endpoint, not a global outage: check each API route's status code; the
   broken one points at the changed table.

---

## L17 — Never share one AsyncSession across parallel LLM tool calls

**Trigger:** an agent turn where the model emits more than one tool call
(e.g. `create_lead` + `get_availability`), with every tool reading the same
session out of a ContextVar.

**Mistake to avoid:** assuming LangGraph runs tools sequentially. It fans
them out with `asyncio.gather`, and `AsyncSession` is not safe for
concurrent use. The loud failure is *"This session is provisioning a new
connection; concurrent operations are not permitted"*; the quiet one is a
**lost write** — one coroutine's flush clears the unit-of-work bookkeeping
for an attribute another just set, so the UPDATE never happens and nothing
raises. In prod this dropped
`conversations.state_json["last_offered_slots"]`, which blanked the next
turn's state prompt and its refinement safety net, and the agent told a
customer a wide-open day had only two 8 AM slots. It survived a month
because the one trace it left — `tool_log.write_failed` — was logged at
`warning` with no conversation id.

**Rule:**

1. Any tool body that touches the shared session runs under a per-turn
   `asyncio.Lock` (`@serialize_session` in `app/agents/context.py`). Tools
   are DB-bound, so serializing costs nothing.
2. Don't "fix" this by disabling parallel tool calls on the model — it is
   provider-specific, reverts silently on a model or library change, and
   leaves the session unsafe.
3. Write conversation state with an explicit `await db.flush()`. A pending
   write that another coroutine can discard is indistinguishable from a
   write that never happened.
4. Diagnostic recipe: `conversations.system_prompt ILIKE '%current
   conversation state%'` on the affected turn. False when slots were
   already offered = the state write was lost, and every "call the tool
   again" instruction was missing from that turn's prompt.

---

## L18 — A tool must never assert exhaustiveness over a list it truncated

**Trigger:** a tool that queries more results than it returns — availability
slots, search hits, catalog items — and prepends instructions to the model.

**Mistake to avoid:** `get_availability` looked up 6 slots, showed 2, and
labelled them *"Only the slots listed below are currently bookable. Do not
offer or book any date/time not listed here."* The model believed it and
told a customer a day with 18 openings was full. The sentence was written
as an anti-hallucination guard, but it silently doubled as a factual claim
about the calendar that the tool had no basis for.

**Rule:**

1. Separate the two jobs. Constraint: *"only book times this tool
   returned."* Fact: *"showing 2 of 18 open times on Monday July 27 (8:00
   AM to 4:30 PM)."* Never let one sentence do both.
2. If the response reports a count, the lookup behind it must be uncapped
   for that scope. Cap multi-day scans, not the day you're describing.
3. Truncate by *spread*, not by *head*: two adjacent 30-minute starts read
   as "we're nearly full" even without a false claim.
4. Domain sanity check before shipping: the tool said "no afternoon
   availability" while `provider_availability` said 8:00–18:00 with zero
   bookings. Any answer contradicting the source tables is a bug, however
   confidently the model phrased it.

## L19 — Flushing inside a GET handler expires `updated_at` and breaks response serialization

**Trigger:** any endpoint that *writes* during a read — lazy backfills,
cache-on-read, "score it when someone opens it" — where the handler
mutates an ORM object, flushes, and then returns that same object under a
`response_model`.

**Mistake to avoid:** assuming a flush leaves the object safe to
serialize. `TimestampMixin.updated_at` (`api/app/models/base.py:34`) has
`onupdate=func.now()`, a **server-side** default. After the UPDATE,
SQLAlchemy marks that column expired, so the next attribute read has to
re-fetch it from the database. When that read is Pydantic serializing the
response, it happens outside the async greenlet and raises:

```
MissingGreenlet: greenlet_spawn has not been called; can't call await_only() here
```

surfacing as a FastAPI `ResponseValidationError` on the `updated_at`
field — which reads like a schema bug, not a session-state bug. The write
itself succeeds and is logged, so the symptom points away from the cause.

**Specific instance:** `ensure_conversation_sentiment` wrote
`conversations.state_json` and flushed inside `GET /conversations/{id}`.
Every request 500'd on response validation even though
`conversation.sentiment.written` appeared in the log.

**A second symptom from the same root cause, found later:** the inbox is
sorted by `updated_at`, so the onupdate meant *opening* a conversation
bumped it to the top of the owner's list. Reading reordered the list.

Both are fixed by pinning the column instead of refreshing it, since
sentiment is a derived read and not customer activity:

```python
prior = conv.updated_at
conv.state_json = state
conv.updated_at = prior
flag_modified(conv, "updated_at")   # ← required; see rule 2
await db.flush()
```

**Rule:**

1. **Decide whether the write is *activity* or a *derived read*.** A derived
   read (scoring, caching, backfilling) must not touch `updated_at` — any
   list sorted by it will silently reorder when someone merely looks at a
   row. If it genuinely is activity, instead refresh the server-generated
   columns before returning: `db.refresh(obj, attribute_names=[...])`,
   targeted, never a bare `db.refresh(obj)` (a bare refresh reloads
   relationships, and most of ours are `lazy="raise"` — trading this error
   for a different one).

2. **`obj.col = obj.col` does nothing.** Assigning a column its existing
   value produces no history change, so SQLAlchemy leaves it out of the
   UPDATE entirely and the `onupdate` fires as if you'd never set it. You
   need `flag_modified(obj, "col")` to force it into the SET clause. This
   failed silently in exactly the way the bug did — the test asserting
   `updated_at` was unchanged is what caught it.
3. **The existing `ensure_lead_summary` path dodges this by accident, not
   by design.** `LeadRead` happens not to expose `updated_at`, so nothing
   ever touches the expired attribute. Don't read that as proof the
   pattern is safe — the next schema that adds `updated_at` inherits the
   bug.
4. **Endpoint tests catch this; unit tests never will.** The unit tests
   for the writer passed the whole time, because nothing serialized the
   object afterwards. Any lazy-write-on-read needs at least one test that
   goes through the actual route and asserts a 200.
5. **Related to L17** (never share an AsyncSession across parallel tool
   calls) — same underlying theme: the session's post-flush state is part
   of your function's contract, not an implementation detail. L17 is about
   *losing* a write; L19 is about a write that succeeds and then poisons
   the response.

**Second instance, found via TDD (2026-09-26):** adding eager
`ensure_conversation_sentiment(..., force=True)` to the Vapi end-of-call
webhook (`api/app/api/v1/vapi.py`) hit this from the *write* side instead
of the read side. The webhook sets `conv.status = "closed"` and flushes
(to persist transcript messages) before the new call — that UPDATE alone
expires `updated_at`, so `ensure_conversation_sentiment`'s own read of
`conv.updated_at` (to pin it, per rule above) raised `MissingGreenlet`
before the function got anywhere near its LLM call. Rule 4 predicted
this exactly: the unit tests for `ensure_conversation_sentiment` all
passed throughout, because none of them flush an unrelated column change
immediately beforehand; only the webhook endpoint test (asserting a 200
and reading the persisted row back) caught it. Fixed the same way rule 1
prescribes: `await db.refresh(conv, attribute_names=["updated_at"])`
before the call, not a bare `db.refresh(conv)` — `Conversation.customer`
is `lazy="raise"` and a bare refresh would touch it.

## L20 — A tool's docstring is a prompt; describe unmet needs, not moods

**Trigger:** writing or editing the docstring of an agent `@tool`, or any
hand-written tool `description` in a provider payload (Vapi, OpenAI
function-calling, MCP).

**Mistake to avoid:** treating the docstring as documentation for humans.
LangGraph's `create_react_agent` calls `model.bind_tools(tools)`, which
turns each docstring into the JSON-schema description sent to the model on
**every** request. It is the selection instruction. Wording it loosely
changes product behavior for every customer.

The specific failure shape: writing trigger conditions as **emotional
states** rather than **unmet needs**. `handoff_to_human` said *"Use when:
the customer is upset or frustrated."* A customer typed five words — *"I am
not happy"* — with no stated cause, and the agent escalated and told them to
wait one business day. Their very next message was *"My AC is broken"*: an
ordinary request it handled fine once it heard it. The model obeyed
correctly; the instruction was wrong.

**Rule:**

1. **Gate tools on need, not mood.** "The customer is upset" is true of
   almost every inbound service call — their equipment is broken. Require
   evidence the agent has already tried and failed: *"upset about something
   you have already tried and failed to resolve."*
2. **Add the explicit negative.** A list of "use when" bullets is read as
   permissive. If there's a common false trigger, name it: *"Do NOT
   escalate when the customer has only said they are unhappy without saying
   why — ask what is going on first."* The positive list alone did not stop
   the behavior; the negative sentence did.
3. **Grep for a second copy before declaring it fixed.** Chat reads the
   docstring; voice reads a hand-written string in
   `agent_config_service.py`'s Vapi payload. Fixing only the docstring fixes
   the widget and leaves the phone agent on the old rule — a channel split
   nobody would notice until a caller hit it. Any tool-instruction change
   must check both.
4. **Prompt changes deserve prompt tests.** Behavior tests need a live model;
   a test asserting the *wording* (`tests/agents/test_handoff_instructions.py`)
   is free, hermetic, and catches both a silent revert and the chat/voice
   drift. Assert the tightening AND the legitimate triggers that must
   survive, so the next edit can't over-correct into never escalating.
5. **Verify both directions against a live agent before shipping.** Replay
   the case that was wrong (must now ask) *and* cases that must still fire
   (out-of-scope request, customer explicitly asks for a person). Confirm
   from `tool_logs`, not from the reply text — the agent can describe an
   escalation it never performed.

## L21 — A prompt change isn't shipped until every live Vapi assistant is redeployed

**Date:** 2026-09-25
**Correction from David:** *"in the future, if the updated prompt needs to be
pushed to vapi, you should do it automatically without me telling you
explicitly."*

Vapi stores each assistant's system prompt and tool schema at Vapi, not read
live from our DB. Web chat renders the prompt per request, so a prompt change
takes effect there on deploy — but every phone line keeps its old copy until
`scripts/deploy_vapi_assistant.py` pushes it. I shipped the provider/hours/
contact prompt fixes, redeployed only the three prospect assistants, and left
Mike's HVAC and NuMe stale for ten days, then reported the redeploy as an
optional manual step for the founder.

1. **Treat the redeploy as part of the change, not a follow-up.** Any edit to
   `concierge.j2`, `render_system_prompt`, `render_vapi_assistant`, or a tool
   schema means every business with a `vapi_assistant_id` is now out of date.
   Redeploy them in the same session and verify, the same way we run
   migrations rather than handing over a "you should run this" note.
2. **Prove staleness instead of guessing it.** `GET /assistant/{id}` returns
   the live prompt and tool list; diff it against
   `render_vapi_assistant(business_id, db)`. "Prompt lines differing: 0 and
   tools identical" for every row is the check — `vapi_deployed_at` only says
   when a push happened, not whether the content still matches.
3. **Check what the new prompt will now assert before pushing it.** The added
   Contact section plus "never make up phone numbers" turned Mike's HVAC's
   `+1 425-555-0100` seed placeholder into a number the agent would confidently
   read out to callers. A prompt change can make previously-inert bad data
   load-bearing, so audit the fields the new sections render.
4. **Scope the blast radius deliberately.** `make deploy-vapi` pushes every
   business at once; `--business-id` pushes one. Prefer per-business pushes
   when only some are stale, so an unrelated business's line doesn't change
   as a side effect of an unrelated fix.

---

## L22 — Run the `plan`/dry-run step of any infra-apply tool before the `apply` step, even when the generated config "looks" correct

**Trigger:** using an infra-as-code or config-migration tool against a
service that already has live, hand-configured state (env vars, source
connections, settings never expressed as code before) — Railway
`config migrate`/`config apply`, Terraform, Pulumi, any tool that
diffs "desired state" against "actual state" and reconciles by deleting
what's not declared.

**Mistake to avoid:** trusting that a generated config file is safe to
apply because it round-trips the fields you know about (service name,
`preDeploy` command) and reads as correct on inspection. These tools
typically treat *omission* as *desired absence* — anything not in the
file is something the tool believes should be deleted, not left alone.
A first-time IaC adoption for an existing service almost never captures
100% of that service's live state (env vars, integrations, connections)
on the first generation pass.

**Specific instance:** `railway config migrate` generated
`.railway/railway.ts` for the `avansa` API service. The file looked
right after fixing a service-name typo. Running `railway config plan`
(the tool's own dry-run) before `apply` showed "0 to add, 2 to change,
**30 to destroy**" — it would have deleted all 30 production
environment variables and disconnected the GitHub source repo
connection, because the generated file never declared them. Caught
before anything was applied; pivoted to a simpler dashboard-native
setting instead (docs/BACKLOG.md, docs/PRODUCTION_SETUP.md).

**Rule:**

1. **Never run an `apply`/`up`/`push` step against live infra without
   first running that same tool's own `plan`/`diff`/`--dry-run` step**
   — not a manual read-through of the generated file. The tool knows
   its own reconciliation semantics; a human read of "does this file
   look right" cannot substitute for it.
2. **A file "round-tripping the fields you already thought about" is
   not evidence it's complete.** The dangerous gaps are exactly the
   fields you didn't think to check (secrets, connections, integrations)
   — the same blind spot that produced the incomplete file in the
   first place will also produce a false sense of review confidence.
3. **If the plan shows any destroy count on state you didn't
   explicitly intend to remove, stop and find a narrower path** (a
   native dashboard setting, a scoped flag, hand-preserving the
   untouched fields) rather than trying to patch the generated file
   into completeness under time pressure.
4. **Report the near-miss plainly, including the exact blast radius
   the plan revealed** ("would have deleted 30 env vars and
   disconnected the GitHub source") — this is the kind of thing that
   should never be discovered after the fact by the user.

## L23 — Verify a config change at the object that does the I/O; patch process-wide state once, not per task

**Trigger:** changing a client setting (retries, timeouts, base URL, creds) on
an already-built SDK wrapper, or patching module globals from code that can
run concurrently (asyncio tasks, threads).

**Mistakes to avoid (both from the 2026-09-30 eval build):**
1. `ChatOpenAI(...).model_copy(update={"max_retries": 8})` changes the field
   but not the `openai.AsyncOpenAI` client ChatOpenAI built at construction,
   which still retried twice — runs kept dying of 429s. The unit test asserted
   on the field, so it passed while the behavior was unchanged. (ChatAnthropic
   reads the field lazily, so the same code worked there — provider wrappers
   differ.)
2. A per-run `with patch.object(sms_module, "send_sms", …)` looks safe until
   two runs overlap: the first to exit restores the real sender (and the real
   Twilio creds) while the second is mid-conversation.

**Rule:**
1. Assert on the object that performs the request (`llm.root_async_client.
   max_retries`, the HTTP transport, the actual socket), not on the config
   field you set. A test that checks the field you just wrote proves nothing.
2. Process-wide patches are applied once (ref-counted: first in applies, last
   out removes); per-run state rides on a `ContextVar`. Add a test with two
   overlapping tasks asserting the patch holds until the last one exits.

## L24 — Never put a concrete example value where the model should use a real one

**Trigger:** writing or editing any text a model reads (system prompt,
tool docstring or schema description, tool result) that shows the model
what to say or pass, where the real value comes from elsewhere: a caller's
number, a lead ID, a URL, a date, a name.

**Mistakes (twice):**
1. A tool description showed an example lead UUID, and the model passed
   that UUID to tools as if it were real (guarded since by
   `test_render_vapi_assistant_does_not_include_copyable_lead_id_example`).
2. 2026-10-02: the caller-ID rule said *Offer this number: "I see you're
   calling from 206-123-4578…"*. Vapi substituted the real caller ID into
   the prompt correctly, and the voice model (gpt-4o-mini) still read out
   the example number to the founder on a live call. The PR's tests only
   checked that the rule text was present, so they passed.

**Rule:**
1. Show the *shape* with a placeholder, never a plausible value:
   "I see you're calling from <the caller-ID number>", not a real-looking
   number. Pair it with an explicit line: "Use the actual value shown
   above; never an example or made-up one."
2. `test_prompt_has_no_copyable_example_values` scans the whole rendered
   prompt (every booking mode, voice and chat) for phone numbers and UUIDs.
   If it fails, fix the template; don't loosen the patterns. Extend the
   patterns when a new kind of copyable value appears (URLs, emails).
3. A "the prompt contains X" test proves the text exists, not what the
   model does with it (same idea as L23). For a prompt change that tells
   the model to *say* something specific, do one live check before
   calling it done: a test call, or a scripted eval scenario.
4. The same goes for things the model must *not* say. 2026-11-15: a rule
   "never say what the business doesn't do (for example 'we only do
   residential')" still produced "residential" in 2 of 6 eval runs; the
   same rule with no example scored 8/8. Describe the forbidden behavior,
   don't quote it.

## L25 — Promote a sister product apart from the main product's CTAs

**Trigger:** adding a link on the avansa.ai landing page (or any product
page) to a different Avansa product, such as the Personal AI Assistant at
my.avansa.ai.

**Mistake:** 2026-10-05: the link went in as a third grey hero button next to
"See chat widget demo", plus a footer link. The founder pointed out it made
the assistant look like part of the front-office product, which it isn't.

**Rule:**
1. Don't put another product's link in the main product's hero, nav or CTA
   rows. Use a visually separate surface: a thin, dismissible announcement
   bar above the nav, in a colour that isn't the brand blue (we used the
   pale amber `--orange-soft` with a "NEW" badge).
2. One sentence saying what the other product does, one link, a shorter
   version for phones.
3. When the placement is a design call, show the options with a preview
   before building, not after.

## L26 — Check a port is free before starting a local preview server

**Trigger:** starting `npx serve` (or any dev server) to show the founder a
page.

**Mistake:** 2026-10-05: `npx serve -l 8080` for web/landing ran while
avansa-assistant's site already held 8080. `curl` returned 200, so it
looked fine, but the founder saw the other project's page.

**Rule:** before starting, run `lsof -i :<port>`; if it's taken, pick another
port. After starting, check the response contains something unique to the
page you meant to serve, not just a 200.

## L27 — No screenshots of a dashboard while a new secret is on screen

**Trigger:** rotating a key through a provider dashboard (Vapi, OpenAI,
Anthropic, Twilio, Supabase) with browser automation, or asking the founder
for a screenshot of that page.

**Mistake:** 2026-10-22, during the Front Office key rotation: a screenshot
taken right after clicking "create key" captured the new Vapi private key in
full. The key had to be deleted and created again.

**Rule:**
1. After any click that creates or reveals a secret, take no screenshot and
   no page read until the dialog is closed or the page reloaded. The founder
   copies the value to the clipboard, and scripts read it from there without
   printing it (check length, prefix and a SHA-256 fingerprint).
2. On pages that can show a secret in full (Vapi API keys), identify keys by
   name and last four characters, not by a screenshot.
3. Deleting or revoking a key is the founder's click. Name the exact row
   (name, last four, created date) and check afterwards that the old key
   gets 401 and the new one 200.

## L28 — Design questions come with a recommendation and its reason

**Trigger:** any time I hand David a product or design decision.

**Mistake:** 2026-11-08, escalation plan review. I ended two replies with bare
open questions ("Claim link vs reply codes? After-hours rule? Live transfer in
scope?") and no pick. David: "remember, when you ask me design questions, give
me recommendations and tell me why."

**Rule:**
1. Every open decision gets my recommendation, a one-line reason, and what it
   costs.
2. If the pick is clear and easy to undo (a plan doc, a default), make it,
   then report it. Only ask about close or hard-to-reverse calls, and lead
   with the recommendation even then.

## L29 — Escalation alerts depend on business hours, so pin the hours in tests

**Trigger:** writing or changing a test that escalates (handoff_to_human, an
emergency create_lead, open_escalation) for a business that has `hours` set,
including the eval business (weekdays 9-5).

**Mistake:** 2026-11-08, Phase 2.2: after-hours holding made a golden test pass
or fail depending on when it ran. On a Sunday night the non-emergency text was
correctly held for Monday, so the test's expected SMS never came.

**Rule:** a test that isn't about hours pins them:
`monkeypatch.setattr("app.services.escalation.business_hours.is_open", lambda *_: True)`
(or False to test holding), or uses a business with no `hours` (unreadable or
missing hours count as open).

## L30 — Check an item is still open before listing it as "needs you"

**Trigger:** a report ending with things David must do, especially after a
/compact resume (2026-11-16: I listed toll-free re-verification as pending;
`tasks/todo.md` and Twilio both showed it approved on 2026-11-11).
**Why:** a summary can carry items that were already closed, and asking David
to redo finished work costs his time and trust in the report.
**How to apply:** for each "needs you" item, grep `tasks/todo.md` and
`docs/BACKLOG.md`, and do a read-only check of the live system where one
exists (Twilio, Vapi, the prod DB) before listing it.

## L31 — Check a setting's rule against each case it covers, and who it actually reaches

**Trigger:** designing a setting or rule that gates more than one kind of
event (emergency vs routine request, owner vs customer, call vs text).
**Mistake:** 2026-11-19, live transfer. One setting covered both "emergency"
and "wants a person", and "after hours only" was justified as "during the day
the caller already rang the office". But the transfer rings the techs' own
cells, not the office line, and a daytime gas smell is as urgent as a night
one. David caught it; we split it (emergencies any time, "wants a person"
after hours only).
**Why:** one reason stretched over cases of different urgency hides the case
where it's wrong, and the owner only finds out on a real emergency.
**How to apply:** for each case the setting covers, write one line: what
happens, when, and whose phone it reaches. If the cases want different
answers, give them separate settings, and lead with that recommendation.

## L32 — Clickable text must look clickable before hover (2026-11-30)
David didn't know the contact page's "Furnace Repair" and "← Contacts" were
links: they were plain text with `hover:underline` only.
**Why:** owners scan the page; a link that only reveals itself on hover (and
never on a phone, which has no hover) reads as a label.
**How to apply:** text links and text-style buttons in the dashboard use
`underline underline-offset-2` always (hover may change color). Never
`hover:underline` alone. Pills, chips and real buttons are exempt.

## L33 — Per-row SQL needs a test with two rows (2026-11-30)
The Contacts stage read "bookings on the contact's latest lead" through a
nested scalar subquery. SQLAlchemy auto-correlates only to the directly
enclosing SELECT, so it silently read the newest lead of *any* contact. Every
test had one customer, where "newest overall" and "newest of theirs" are the
same lead, so it passed for months; prod showed the new Past appointments
chip at 0 with 5 qualifying visits.
**Why:** single-row fixtures can't tell a correlated subquery from an
uncorrelated one.
**How to apply:** any query that derives a value per row (per contact, per
lead) gets at least one test with a second row that would win if the scoping
were wrong. Nested subqueries that must reach an outer table use an explicit
`.correlate(<Model>)`; compile the query and look for a stray
`FROM a, b` when in doubt.

## L34 — Keep what changes between messages apart from what doesn't, and test the order (2026-12-13)
The web chat prompt began with the current time from 2026-05-14 to 2026-12-13. AI
providers discount repeated text only up to the first difference, so the first model
call for every customer message paid full price for the whole prompt. Two "obvious"
fixes were wrong: the end of the prompt recovered only about half the discount (tool
descriptions come after it), and next to the newest message recovered all of it but made
the agent skip the emergency question far more often (45 of 60 tries, against 20 of 60).
**Why:** every model call re-sends the whole prompt, so order is a running cost, and the
same words in another place change what the agent does.
**How to apply:** when building or reviewing an LLM feature, sort what is sent into fixed
(instructions, tools) and changing (time, state), and send the changing part in its own
message. Log input, cached and output tokens from the first version, and check that a
second message really gets the discount. Run the live evals on a pure reorder too, with
extra runs of the safety cases.

## L35 — A cheap fix for money being lost now is raised, not just filed (2026-12-13)
L34's problem was found on 2026-09-30, called a "free win", and written into BACKLOG #36
as one of several ideas. It stayed there for ten weeks. The test-agent plan mentioned it
only in its last cost sentence, and the summary David got left it out until David asked
where the monthly cost came from. The figures quoted were also unmeasured: "9k tokens
per call" was really about 4,300–5,300.
**Why:** David can't weigh a tradeoff that sits in a backlog, and a cost estimate that
skips a known waste makes the waste look like the price.
**How to apply:**
1. If a finding costs money or hurts customers today and takes under a day to fix, say so
   at the top of that session's report with a recommendation. The backlog entry is extra.
2. Before quoting a running cost, look for what makes it bigger than it needs to be, and
   lead with that.
3. Say whether each number is measured or estimated. If one real run can measure it,
   measure it before quoting it.

## L36 — Read the steps in between, not only the final reply (2026-12-13)
On a gas smell, the agent wrote the exact safety instruction in the same step that
alerted the team, and `run_chat_turn` sent only the last message, so the customer never
saw it. The transcript looked like the agent had ignored the rule, which points at the
prompt. In fact the agent had written it every time (120 of 120 tries).
**Why:** an agent's turn can hold several messages. The final reply shows what the
customer got, not what the agent did.
**How to apply:** when an eval shows the agent skipping a step, look at every message of
that turn, tool-call messages included, before touching the prompt. Anything the customer
must see (safety words, consent text) is guaranteed in code, with a test.
