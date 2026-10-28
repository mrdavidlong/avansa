# Team / owner invites — email delivery & link fallback

Handoff doc for setting up reliable invite delivery. Covers what was fixed, how
to configure email (incl. Google Workspace), an optional "copy invite link"
fallback, what the link looks like, and the security model.

> **Status as of 2026-06-21:** invites work end-to-end against Supabase. The
> only remaining issue is **email delivery throttling** on Supabase's built-in
> sender. No code change is required to send email — it's a Supabase dashboard
> config (Option A). Option B (link fallback) is an optional code change,
> specced below for a fresh thread to implement.

---

## 1. Background — what was broken and what we fixed

- **Bug:** the Supabase client called `POST /auth/v1/admin/invite`, which does
  not exist in GoTrue → **404 → RuntimeError → uncaught 500**. In the browser a
  CORS-less 500 surfaces as the misleading **"Failed to fetch."**
- **Fix:** corrected the endpoint to **`POST /auth/v1/invite`** (the real
  GoTrue invite route) in `api/app/services/supabase_admin.py`. Verified against
  the live project — it now returns a real Supabase `user_id`. The new-format
  `sb_secret_…` service-role key authenticates fine.
- **Also:** Supabase failures now raise a typed `SupabaseAdminError(status,
  detail)` that the `team` and `admin` invite endpoints catch and return as a
  clean, CORS-safe **502 with a readable message** (e.g. the rate-limit text you
  see in the UI) instead of an opaque 500.

So the invite *flow* is correct. What remains is **how the email gets
delivered**.

---

## 2. Why invites throttle today

`/auth/v1/invite` makes **Supabase** send the magic-link email. By default that
goes through Supabase's **built-in shared email service**, which is:

- **Dev-only**, shared across all free projects.
- Rate-limited to ~**2–4 emails/hour per project** → the `429
  over_email_send_rate_limit` you hit.
- Poor deliverability (generic Supabase sender domain you don't own → spam).

The fix is to send through your own provider (custom SMTP). Then you also get a
much higher, configurable rate limit and real deliverability.

---

## 3. Option A — custom SMTP (the production fix)

### 3a. Does Google Workspace work? Yes.

You can use Google Workspace as the SMTP provider. Two ways:

**Method 1 — Gmail App Password (simplest, good for pilots)**
- Use a dedicated mailbox, e.g. `noreply@avansa.ai`.
- That account needs **2-Step Verification ON**, then create an **App Password**
  (Google Account → Security → App passwords). It's a 16-char password.
- Supabase SMTP settings:
  - Host: `smtp.gmail.com`
  - Port: `465` (SSL) or `587` (TLS/STARTTLS)
  - Username: the full mailbox address (`noreply@avansa.ai`)
  - Password: the App Password
  - Sender email: same mailbox (Gmail tends to **rewrite the From** to the
    authenticated account unless you set up a verified "Send mail as" alias)
- **Sending limit:** ~**2,000 messages/day** on Workspace (500/day on consumer
  Gmail). Fine for pilots; not for blast volume.

**Method 2 — Workspace SMTP relay (better for transactional)**
- Configure in **Google Admin console → Apps → Google Workspace → Gmail →
  Routing → "SMTP relay service."** Allow your sending IP/SMTP-auth and
  addresses in your domain.
- Host: `smtp-relay.gmail.com`, Port `587`.
- Lets you send **as any address on your domain** (clean `From`), higher
  throughput (**up to ~10,000 recipients/day**). Needs Workspace-admin setup.

**Honest take:** Workspace is fine to *start* (Method 1 in ~10 minutes). For
real deliverability + volume + bounce/complaint webhooks, a purpose-built
transactional provider (**Resend**, **AWS SES**, **Postmark**) is better. You
can switch later without code changes — it's all Supabase SMTP config.

### 3a-bis. Workspace vs Resend — which to set up now?

Both require the **same domain-DNS work** (SPF/DKIM/DMARC). That DNS effort does
**not** transfer between providers, but it's a one-time ~10 min either way — so
the "don't redo twice" concern is really about the Supabase SMTP fields, not the
DNS.

**Setup time**

| Step | Google Workspace (App Password) | Resend |
| --- | --- | --- |
| Account | Already have it | New signup (~2 min) |
| Domain DNS (SPF/DKIM/DMARC) | Enable DKIM + verify SPF/DMARC | Add their records |
| Supabase SMTP fields | ~5 min | ~5 min |
| Propagation wait | Minutes–hours | Minutes–hours |
| **Realistic total** | **~10–15 min** | **~20–30 min** |

**Pros / cons**

*Google Workspace (Gmail SMTP)*
- ✅ Already paid for; no new vendor
- ✅ Fine deliverability at low volume (esp. Gmail→Gmail)
- ❌ Not built for transactional — **no per-message delivery logs, no
  bounce/complaint webhooks** (a silently-failed invite is invisible)
- ❌ App-Password method **rewrites the From** to the mailbox unless you set up a
  send-as alias (branding needs extra work, or use the SMTP relay)
- ❌ Daily caps (~2,000/day; relay ~10k/day); Google may throttle automated sends
- ❌ Some org policies disable App Passwords/SMTP

*Resend*
- ✅ **Purpose-built for auth/transactional** — per-email delivery logs +
  bounce/complaint webhooks (you can *see* if an invite landed)
- ✅ Sends cleanly **as your domain** out of the box (`noreply@avansa.ai`)
- ✅ Free tier covers pilots (~3k/month, 100/day); cheap to scale, **no
  re-config when volume grows**
- ✅ First-class Supabase SMTP docs
- ❌ One more vendor account
- ❌ Free tier 100/day cap (irrelevant at this stage)

**Recommendation: go straight to Resend.** Workspace's only real edge is "already
paid for," worth ~10 minutes. Against that: (1) you'd likely migrate to Resend
later anyway and redo both Supabase SMTP config *and* DNS; (2) **delivery
visibility matters here** — an invite *is* the onboarding step, and Workspace
gives zero per-message observability; (3) clean domain sending with no From
rewrite. The only case for Workspace: you need invite email working in the next
10 minutes for a live demo and can't wait on a new account.

### 3b. Steps (any provider)

1. Get SMTP creds (host/port/user/pass) from the provider (or Workspace above).
2. **Verify your sending domain** — add the provider's **SPF, DKIM, DMARC** DNS
   records. (Workspace: enable **DKIM** in Admin console → Apps → Gmail →
   Authenticate email; ensure SPF/DMARC for `avansa.ai`.) This is what keeps
   invites out of spam — don't skip it.
3. Supabase Dashboard → **Authentication → Emails → SMTP Settings** → enable
   **Custom SMTP**, fill in sender email/name + host/port/user/pass. Save.
4. Supabase Dashboard → **Authentication → Rate Limits → "Rate limit for sending
   emails"** → raise it (locked low on the built-in sender; ~30/hour default
   once custom SMTP is on, configurable higher).
5. **Authentication → URL Configuration → Redirect URLs:** add your real app
   URLs (e.g. `https://frontoffice.avansa.ai/**`). See §5 — links currently fall back to
   `http://localhost:3000` because prod URLs aren't allow-listed yet.
6. (Optional) **Authentication → Emails → Templates → "Invite user"** — brand
   the email.

No env or code changes needed for Option A.

---

## 4. Option B — "copy invite link" fallback (optional code change)

Goal you asked for: **use the link only when email fails**, not always.

Supabase has `POST /auth/v1/admin/generate_link` (type `invite`) which **returns
the magic link without sending any email** — verified working against the
project (returns `action_link`). So the design is:

1. **Primary:** call `/auth/v1/invite` (sends the email).
2. **On failure** (e.g. 429 rate limit, SMTP error → `SupabaseAdminError`):
   automatically call `/auth/v1/admin/generate_link` to get the `action_link`,
   still create the local `users` row, and return `invite_url` set + a flag like
   `email_sent=False`.
3. **Dashboard:** the Team tab already renders `invite_url` when present (the
   `via_stub` path). Extend it to show a **"Copy invite link"** button when
   `email_sent=False`, with copy-to-clipboard. The owner then delivers the link
   manually (text, their own email, etc.).

This makes invites resilient: email when it works, manual link when it doesn't —
no hard dependency on SMTP being configured.

### Implementation notes / open questions for the new thread
- Add a `generate_invite_link(email, redirect_to)` method to `SupabaseAdmin`
  (POST `/auth/v1/admin/generate_link`, body `{"type":"invite","email":…,
  "redirect_to":…}`, read `action_link`).
- **Edge case to verify:** does `/auth/v1/invite` create the user *before* it
  fails on the email send (429)? If so, the fallback `generate_link` runs for an
  already-existing user — confirm it regenerates a link rather than erroring
  `email_exists`. Add a test for the "email throttled → fallback link" path.
- Plumb an `email_sent: bool` (or reuse `via_stub` semantics) through
  `InviteResult` → `UserInviteResponse` → the Team/Admin UI.
- Apply to **both** call sites: `api/app/api/v1/team.py` (staff) and
  `api/app/api/v1/admin.py` (owner).

---

## 5. What the link looks like

Real example from this project (token redacted):

```
https://ugdajhafiuvrbneyzbdk.supabase.co/auth/v1/verify
    ?token=<single-use-token>
    &type=invite
    &redirect_to=http://localhost:3000
```

- It points at **your Supabase project's** `/auth/v1/verify` endpoint, not your
  app directly.
- Clicking it: Supabase **verifies the token**, establishes a session, then
  **redirects to `redirect_to`** (your app), where the invitee sets their
  password on first sign-in.
- `redirect_to` must be in the Supabase **Redirect URLs allowlist**, otherwise
  it falls back to the project **Site URL** — which is why the captured link
  shows `http://localhost:3000`. Add prod URLs (see §3b step 5).

---

## 6. Security — is it a problem if the inviter holds the link?

**The link is a single-use, time-limited bearer credential — treat it like a
temporary password.** Whoever opens it can complete signup as the *invited
email* and set its password.

Key properties that bound the risk:

- **Role is set server-side, not in the link.** We create the local `users` row
  with the role (`staff`/`owner`) and tie it to the email; the Supabase link
  only proves control of that email. A leaked link can't *elevate* the role —
  the holder becomes that email's user with the role we pre-assigned, scoped to
  that **one business** (tenant isolation holds).
- **Single-use.** Once verified, the token is consumed and dead.
- **Time-limited.** Invite links expire (Supabase default ~24h, configurable;
  magic links 1h). Expired links are useless.
- **HTTPS only**, and we **don't log the link** server-side (bodies/links are
  not logged at INFO).

On "the inviter has the link":
- The inviter is an **owner of the same business**, who already has
  **equal-or-greater** privilege than the staff member they're inviting. So an
  owner seeing a staff invite link is **not a privilege escalation** —
  within-tenant they could grant that access anyway.
- The real risk is **leakage to an outsider** (forwarded, screenshotted, pasted
  into an insecure channel). That's the same risk as the email itself being
  read by anyone with inbox access — Option B just shifts delivery trust from
  the mail provider to the owner's manual handling.
- **Inviting an owner is more sensitive** (the link grants owner access). Same
  mitigations; consider shorter expiry and an audit-log entry (admin owner
  invites already write a `ToolLog`).

**Mitigations for the copy-link UI (Option B):** show the link only to the
authenticated owner who initiated it, over HTTPS; don't persist it; rely on
single-use + short expiry; never log it.

---

## 7. Recommended plan

1. **Now / production:** do **Option A** with Google Workspace (Method 1 App
   Password to start), verify domain DNS, raise the rate limit, add prod
   redirect URLs. ~15 min, no code.
2. **Resilience:** implement **Option B** (auto-fallback copy-link) so invites
   never hard-fail on email. Small, well-scoped change (see §4).
3. **Scale later:** if invite/email volume grows or deliverability matters,
   move SMTP from Workspace to Resend/SES — config-only.

### Code already in place (the fix, this branch)
- `api/app/services/supabase_admin.py` — correct `/auth/v1/invite` path +
  `SupabaseAdminError`.
- `api/app/api/v1/team.py`, `api/app/api/v1/admin.py` — catch
  `SupabaseAdminError` → clean 502.
