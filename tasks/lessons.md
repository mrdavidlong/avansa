# Lessons

Mistakes made in this repo and how to avoid them. Each entry: the rule, **Why**
(what happened), **How to apply**. Keep entries short and keep their numbers:
other docs cite them. Update an existing entry before adding a new one.

---

## L1 — Don't invent third-party SaaS UI affordances
**Why:** I told David to click an edit icon on a Vapi private key. There is none:
keys are immutable (reveal, copy, delete only).
**How to apply:** name only controls visible in David's screenshot, or check the
provider's current docs, or hedge ("usually a pencil icon; tell me what you see").
If a workflow assumes an object can be edited in place, say so up front.

## L2 — Don't recommend security hygiene without pricing the ops cost
**Why:** I pushed limiting a Vapi key to today's assistant IDs. Keys are immutable,
so every new business onboarded would have forced a key rotation.
**How to apply:** before recommending a credential restriction, ask how often the
restricted set changes, whether separate accounts or projects give the same
isolation without churn, and what threat it really stops. Give the hardening and
its running cost in the same recommendation.

## L3 — Match model selection to surface, not to environment
**Why:** I argued phone should stay on gpt-4o. First-token latency, felt every turn
of a call, mattered more than persona drift, so voice went to mini.
**How to apply:** pick the model per surface by its main pressure: voice is
latency, chat is tool routing and state, background jobs are cost, embeddings are
stability. Production and dev don't change that. Keep one setting per surface
(`*_chat_model`, `*_voice_model`), never one shared `*_model`.

## L4 — `NEXT_PUBLIC_*` env vars only work in bundled frameworks
**Why:** I had David set Vercel env vars for the static `web/landing/` site. No
bundler means nothing injects them; the hardcoded fallbacks shipped.
**How to apply:** check the deploy type first ("No framework detected" = static).
For static sites change the source file, or add an explicit build step. If
`curl` shows the old literal in the deployed HTML, it's not a cache problem.

## L5 — Idempotency checks must validate shape, not truthiness
**Why:** `provision_phones.py` skipped any business with a truthy
`vapi_phone_number`. Seed data held display strings there, so nothing was
provisioned and demo pages shipped dead numbers (~45 min to find).
**How to apply:** "already done" checks verify every field the creator writes
together (number + id, token + expiry). Never put display-formatted values in
structured fields, even in seed data. Clean the bad rows in the same change, and
add a test that starts from the stale placeholder and asserts the work ran.

## L6 — `.gitignore` rules from language templates can silently exclude source
**Why:** the Python template's bare `lib/` ignored `web/app/lib/` (TypeScript
source) for weeks; the first Vercel build failed on `@/lib/supabase`.
**How to apply:** anchor generic names (`lib/`, `build/`, `dist/`, `out/`) to
where that language lives. Check with `git check-ignore -v`. On "module not
found" for a file that exists locally, run `git ls-files <path>` first.

## L7 — Vercel framework auto-detection can silently fail; pin it in `vercel.json`
**Why:** the dashboard built ("Ready", all routes listed) but served 404 on every
URL. Three hours and a full project recreate later, an explicit `vercel.json`
fixed it at once.
**How to apply:** commit `vercel.json` on day one with `framework`,
`buildCommand`, `installCommand` and `outputDirectory` (see `web/app/vercel.json`).
Judge a deploy by `curl -I` (200, `x-matched-path`), not by the dashboard status.

## L8 — Cookies are per-origin; a new domain is a fresh client state
**Why:** `BusinessSwitcher` wrote an admin-only cookie for every user. The old
`.vercel.app` host had an older cookie and worked; on `app.avansa.ai` every page
returned 403.
**How to apply:** test cookie paths in a fresh incognito window on the real
target host. Code that writes a cookie must be safe with it absent, gate the write
on the role, and clear stale values on load. For "host A works, host B doesn't",
diff the cookies on both first.

## L9 — Never hand the LLM a UUID it might pass back as a different ID
**Why:** `create_booking` returned "Booking confirmed (ID: …)". Two turns later the
model passed that booking id as `lead_id` to `reschedule_booking`, which failed.
**How to apply:** keep internal ids out of tool replies unless a later tool needs
them (log them instead). A tool keyed on the lead must tolerate a related entity's
id and re-derive from the conversation; audit sibling tools for the same fallback.
Every early-return branch writes a `tool_logs` entry.

## L10 — `toLocaleString` without a `timeZone` is a hidden Vercel-vs-localhost bug
**Why:** Server Components run in UTC on Vercel, so every dashboard time showed
7–8 hours off, and the booking edit form saved the wrong time back.
**How to apply:** every `toLocale*String` call passes `timeZone`, taken from
`businesses.timezone` (never the browser or server clock). `datetime-local`
inputs convert both ways (see `naiveLocalToUTC` in
`web/app/app/bookings/[id]/page.tsx`). Grep for `toLocale` on any PR that shows
times.

## L11 — OpenAI billing is per-organization; projects are tagging, not silos
**Why:** dev and prod both hit `insufficient_quota`. Three project pages showing
$0 were one org wallet; adding credit once fixed both.
**How to apply:** on `insufficient_quota`, check the org balance. Keep
auto-recharge on for prod. Use one key per environment from its own project.
Log the upstream error code so a quota error isn't hidden behind "having trouble
connecting".

## L12 — Google OAuth verification requires Publish *first*; Testing mode has no submission form
**Why:** my runbook said submit for verification, then publish. In Testing mode
the Verification Center has no form; David hit that banner.
**How to apply:** the order is branding → demo video → Publish to Production →
submit → 2–6 week review. Say up front that every user sees the "unverified app"
warning until approval. Check a provider's step order in its docs before writing
a runbook, and fix the runbook in the same turn a screenshot proves it wrong.

## L13 — `qlmanage` is not an SVG rasterizer; verify pixels before shipping a generated logo
**Why:** `qlmanage -t` pasted a 64×64 SVG into the corner of a white 120×120
canvas; that PNG went onto the Google consent screen.
**How to apply:** rasterize with `rsvg-convert`, Inkscape, or a checked-in script
(`web/landing/render_icon.py`). Pixel-sample corners, center and each expected
color before shipping. Update the regeneration instructions in the same commit,
and check the asset where it is actually shown.

## L14 — "Disconnect" on a third-party integration must revoke at the third party, not just delete the local row
**Why:** `disconnect_google()` deleted our row but never called Google's revoke
endpoint, so Avansa stayed listed in the user's Google permissions, which Google
review would have rejected.
**How to apply:** every disconnect revokes at the provider (OAuth: RFC 7009
revoke with the refresh token; webhooks: stop the channel; pasted keys: tell the
user to rotate). Best effort: log a failure and still finish locally; treat
"already revoked" as success. Test that the HTTP call went out, and check the
provider's own access page by hand.

## L15 — A Google Workspace account ≠ access to every Google service; check admin gating before recommending "use the branded account"
**Why:** I told David to upload the verification video from his Workspace
account. YouTube is an "Additional Service", off by default with up to 24h to
enable, and the video was Unlisted, so branding didn't matter.
**How to apply:** for anything beyond Gmail, Calendar, Drive and Meet, check
whether Workspace gates it. Match the account to the audience: public assets get
the branded account, reviewer-only assets can use the personal one. If gating
blocks it mid-deadline, offer the personal account in the same turn.

## L16 — After adding an Alembic migration, apply it to the running dev DB before declaring done
**Why:** a new column was committed but never migrated; every bookings query 500'd
while pytest passed (SQLite builds its schema from the models).
**How to apply:** run `make migrate` and check `alembic current` equals `heads`,
then curl an endpoint that touches the changed table. If only some tiles are
empty, look for one route returning 500.

## L17 — Never share one AsyncSession across parallel LLM tool calls
**Why:** LangGraph runs a turn's tool calls with `asyncio.gather`. One flush
silently dropped another's write to `last_offered_slots`, and the agent called a
wide-open day nearly full. The only trace was a `warning` with no conversation id.
**How to apply:** tools that touch the session run under `@serialize_session`
(`app/agents/context.py`). Don't rely on turning off parallel tool calls. Write
conversation state with an explicit `await db.flush()`.

## L18 — A tool must never assert exhaustiveness over a list it truncated
**Why:** `get_availability` showed 2 of 18 open slots under "Only the slots listed
below are bookable", and the agent told a customer the day was full.
**How to apply:** keep the constraint ("only book times this tool returned")
apart from the fact ("showing 2 of 18 open times, 8:00 AM to 4:30 PM"). A
reported count needs an uncapped lookup. Pick a spread of times, not the first
few. Check the answer against the source tables.

## L19 — Flushing inside a GET handler expires `updated_at` and breaks response serialization
**Why:** sentiment scoring wrote and flushed inside `GET /conversations/{id}`.
`updated_at` has a server-side `onupdate`, so it expired, and serializing it
raised `MissingGreenlet` (shown as a response validation error). Opening a chat
also moved it to the top of the inbox.
**How to apply:** a derived write (score, cache, backfill) pins `updated_at`:
save it, reassign it, call `flag_modified(obj, "updated_at")` (plain reassignment
does nothing), then flush. For real activity, use
`db.refresh(obj, attribute_names=["updated_at"])`, never a bare refresh
(`lazy="raise"` relationships). Test through the route. The same error hit the
Vapi end-of-call webhook from the write side (2026-09-26): an earlier flush had
already expired the column.

## L20 — A tool's docstring is a prompt; describe unmet needs, not moods
**Why:** `handoff_to_human` said "use when the customer is upset". "I am not happy"
escalated a chat whose next message was an ordinary "My AC is broken".
**How to apply:** trigger tools on unmet needs, and name the common false trigger
in a "Do NOT" sentence. Change the Vapi copy in `agent_config_service.py` too.
Add a wording test that keeps the legitimate triggers, and check live in both
directions using `tool_logs`, not the reply text.

## L21 — Deleted 2026-12-14
Moved to Claude's memory (redeploy every live Vapi assistant after a prompt or
tool change). The push script is `api/scripts/deploy_vapi_assistant.py`.

## L22 — Run the `plan`/dry-run step of any infra-apply tool before the `apply` step
**Why:** a generated `railway.ts` looked right, but `railway config plan` showed
"30 to destroy": every prod env var and the GitHub connection, because the file
didn't declare them.
**How to apply:** always run the tool's own plan/diff before apply on live infra.
Any unintended destroy count means stop and find a narrower path. Report the
near miss with its exact blast radius.

## L23 — Verify a config change at the object that does the I/O; patch process-wide state once, not per task
**Why:** `ChatOpenAI.model_copy(update={"max_retries": 8})` changed the field but
not the client it had already built, and the test checked the field. Separately,
per-run SMS patches restored the real sender while another run was still going.
**How to apply:** assert on the object that sends the request
(`llm.root_async_client.max_retries`). Apply process-wide patches once,
ref-counted, keep per-run state in a `ContextVar`, and test two overlapping runs.

## L24 — Never put a concrete example value where the model should use a real one
**Why:** the model passed an example lead UUID to tools as real, and later read an
example caller number aloud on a live call. A quoted "don't say 'we only do
residential'" got said in 2 of 6 runs; without the quote, 8 of 8 passed.
**How to apply:** show the shape with a placeholder ("<the caller-ID number>")
plus "use the real value, never an example". Keep
`test_prompt_has_no_copyable_example_values` passing by fixing the template.
Describe forbidden behavior without quoting it. Check prompt changes live once.

## L25 — Promote a sister product apart from the main product's CTAs
**Why:** a link to the Personal AI Assistant went into the front-office hero
buttons, which made it look like part of that product (2026-10-05).
**How to apply:** use a separate, dismissible announcement bar in a non-brand
color, with one sentence and one link. Show placement options before building.

## L26 — Check a port is free before starting a local preview server
**Why:** `npx serve -l 8080` started while another project held 8080. `curl` got
a 200, and David saw the other project's page.
**How to apply:** run `lsof -i :<port>` first, and check the response for text
unique to the page you meant to serve.

## L27 — No screenshots of a dashboard while a new secret is on screen
**Why:** a screenshot after "create key" captured a new Vapi private key in full;
it had to be recreated (2026-10-22).
**How to apply:** after a click that creates or reveals a secret, take no
screenshot or page read until the dialog closes. David copies the value; scripts
check its length, prefix and SHA-256 without printing it. Name keys by label and
last four. Deleting the old key is David's click; then check it returns 401.

## L28 — Deleted 2026-12-14
Moved to Claude's memory (every design question comes with a recommendation and
its reason).

## L29 — Escalation alerts depend on business hours, so pin the hours in tests
**Why:** after-hours holding made a golden test fail on Sunday nights (2026-11-08).
**How to apply:** a test that isn't about hours pins them with
`monkeypatch.setattr("app.services.escalation.business_hours.is_open", lambda *_: True)`,
or uses a business with no `hours`.

## L30 — Check an item is still open before listing it as "needs you"
**Why:** after a /compact I listed toll-free re-verification as pending; it had
been approved five days earlier (2026-11-16).
**How to apply:** for each "needs you" item, grep `tasks/todo.md` and
`docs/BACKLOG.md`, and check the live system read-only where one exists.

## L31 — Check a setting's rule against each case it covers, and who it actually reaches
**Why:** one live-transfer setting covered emergencies and "wants a person", with
"after hours only" justified by the office line. But it rings techs' cells, and a
daytime gas smell is just as urgent (2026-11-19).
**How to apply:** write one line per case: what happens, when, and whose phone it
reaches. If cases want different answers, split the setting and recommend that.

## L32 — Deleted 2026-12-14
Moved to Claude's memory (dashboard text links are always underlined, never
hover-only).

## L33 — Per-row SQL needs a test with two rows (2026-11-30)
**Why:** a nested scalar subquery auto-correlated only to its direct parent and
read the newest lead of any contact. One-customer tests passed for months.
**How to apply:** any per-row derived value gets a test with a second row that
would win if scoping were wrong. Use an explicit `.correlate(<Model>)`, and look
for a stray `FROM a, b` in the compiled SQL.

## L34 — Keep what changes between messages apart from what doesn't, and test the order (2026-12-13)
**Why:** the chat prompt began with the current time, so prompt caching never
applied. Moving the time to the end recovered only half the saving; putting it
next to the newest message recovered all of it but made the agent skip the
emergency question far more often (45 of 60 against 20 of 60).
**How to apply:** send fixed parts (instructions, tools) first and changing parts
(time, state) in their own message. Log input, cached and output tokens from day
one, and confirm a second message gets the discount. Run the live evals on a pure
reorder, with extra safety runs.

## L35 — A cheap fix for money being lost now is raised, not just filed (2026-12-13)
**Why:** L34's waste sat in BACKLOG #36 for ten weeks, and a cost summary left it
out and quoted unmeasured token counts (9k claimed, 4.3–5.3k real).
**How to apply:** a finding that costs money or hurts customers today and takes
under a day to fix goes at the top of the report with a recommendation. Before
quoting a running cost, look for what inflates it. Mark each number measured or
estimated, and measure it when one run can.

## L36 — Read the steps in between, not only the final reply (2026-12-13)
**Why:** on a gas smell the agent wrote the safety instruction in the same step as
the team alert, and `run_chat_turn` sent only the last message. It looked like a
prompt problem; the agent had written it 120 of 120 times.
**How to apply:** when an eval shows a skipped step, read every message of the
turn, tool calls included, before touching the prompt. Anything the customer must
see is guaranteed in code, with a test.
