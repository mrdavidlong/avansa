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
