# Plan: Backlog #34, owner-alert email fallback when the SMS doesn't arrive

**Status: planned only, not scheduled.** Implementation is deferred until David decides whether another feature goes first.

## Context

#32 (shipped 2026-09-29) records Twilio's delivery status on each owner alert (`state_json.owner_notifications`). The conversation page now shows *that* an escalation text failed, for example with error 30044, but the owner still hasn't heard. A customer waiting for a callback is exactly the trust failure PRD §11 exists to prevent. #34 adds a second channel, email, when an alert SMS fails.

The codebase has no email infrastructure yet (no SMTP/Resend/SES/SendGrid), so this plan includes a small, reusable email sender. #27 (general email channel) and #26 (multiple recipients) can build on it later.

## Estimate

| Phase | What | Who | Effort |
|---|---|---|---|
| 1 | `send_email()` service + config + tests | Claude | ~1.5 h |
| 2 | Fallback logic, trace fields, API schema, web line, tests, docs | Claude | ~3–4 h |
| 3 | Resend account, domain, DNS, API key, live test | David ~15–20 min, Claude drives Chrome | ~30 min + DNS wait (minutes to a few hours) |
| **Total** | | | **~half a day of Claude time, ~20 min of David's** |

Phases 1–2 can be built and fully tested before Phase 3. Without `RESEND_API_KEY`, `send_email` does nothing (same as `send_sms` without Twilio creds), so the code can merge before the account exists.

---

## Decisions: options, tradeoffs, recommendation

### D1. Email provider

| Option | Pros | Cons |
|---|---|---|
| **Resend over `httpx`** (recommended) | Async REST call, the same pattern as Twilio in `app/services/sms.py`. No new dependency (`httpx` is already in the project). Good deliverability. Dashboard with per-message logs and ids. Free tier covers pilot volume. Scales to #27 and customer emails later. | Needs an account, a sending subdomain and 3–4 DNS records at Namecheap (DNS verification wait). |
| Google Workspace SMTP (`smtplib`, app password) | `avansa.ai` already runs Workspace, and root SPF already includes Google, so **no DNS work**. No new vendor. | `smtplib` is blocking, so it has to run in `asyncio.to_thread`. The app password is tied to a person's mailbox and 2FA and breaks if that account changes. Workspace sending caps. No delivery logs or ids. Weak base for #27. |
| SendGrid / Postmark / SES | Mature. | SDK-oriented and heavier setup. SES starts in a sandbox that needs AWS approval to leave. More than a fallback email needs. |

**Recommend Resend.** The one-time DNS step is the only real cost. After that, email looks like the Twilio code and can be reused for #27. Workspace SMTP is a reasonable alternative only if avoiding DNS work matters more than being able to reuse it.

**Sending address:** `alerts@notify.avansa.ai`. A subdomain keeps Resend's MX and SPF records separate from Google Workspace's records on the root `avansa.ai`, so normal company email is unaffected. Sending from the root would mean merging the SPF records, and a mistake there could hurt Workspace deliverability.

### D2. What triggers the fallback

| Option | Pros | Cons |
|---|---|---|
| **Failed/undelivered callback + send-time failure** (recommended) | Covers every case where we *know* the SMS didn't reach the owner: Twilio's async failure (the 30044 case) and `send_sms` failing up front (`error`, `invalid_number`, `opted_out`). No scheduler. | Does not catch a message that is "sent" but silently never delivered with no callback. That's rare. |
| Failed callback only | Smallest change. | Misses send-time failures, even though those are just as certain and easier to catch. |
| Also "no receipt after N minutes" | Catches silent losses and a misconfigured `WEBHOOK_URL`. | No scheduler exists (see #28). This needs Railway cron + an endpoint + state tracking, adding about a day. Carriers often skip the "delivered" receipt anyway, so it would produce false alarms. |

**Recommend the first option.** `skipped_no_creds` is deliberately excluded, because it's the normal local-dev state and would spam in dev.

### D3. Which events

| Option | Pros | Cons |
|---|---|---|
| **Escalation only** (recommended) | It's the only alert where someone is actively waiting on the owner. Low noise. | Missed lead or booking alerts go unnoticed. They are still visible in the dashboard. |
| Escalation + booking + lead | Nothing is lost. | Email noise for events that don't need urgency. Better done properly as #26's per-recipient channel choice. |

Implemented as a `FALLBACK_EVENTS` constant, so adding events later is a one-line change.

### D4. Recipient

| Option | Pros | Cons |
|---|---|---|
| **Login emails of `role="owner"` users for the business** (recommended) | No new setting or UI. Every business already has one. Tenant-scoped by `business_id`. | Can't route to a shared inbox. A seeded or demo owner email may not be a monitored inbox. |
| New `settings_json.notification_email` (falls back to owner login) | Owner controls where it goes. | Adds a Settings field and validation. #26 will redesign recipients anyway, so the field would be thrown away. |

**Recommend owner login emails.** #26 replaces them with a proper recipient list later.

### D5. Sequencing vs #26 / #27

Build `send_email` as a standalone service now (Phase 1). It unblocks #27 without committing to #26's recipient model. Doing #26 first isn't required: #34's recipient lookup is a single function that #26 can later replace.

---

## Implementation

### Phase 1: email sender

- `api/app/core/config.py`: add `resend_api_key: str | None` and `email_from: str | None` (e.g. `"Avansa Alerts <alerts@notify.avansa.ai>"`). Document both in the root `.env.example`.
- **New** `api/app/services/email.py`, mirroring `app/services/sms.py`:
  - `EmailResult` dataclass with `ok`, `id` (Resend message id), `status` (`sent | skipped_no_creds | error`) and `error`.
  - `email_creds_loaded()`: log whether creds are present at startup, like `sms_creds_loaded()`, and hook it in wherever that one is called.
  - `async send_email(to: list[str], subject: str, text: str) -> EmailResult`: `POST https://api.resend.com/emails` with a Bearer token and a timeout. Plain-text body. Does nothing when creds are unset. Never raises; errors come back in the result.

### Phase 2: fallback

- `api/app/models/__init__.py`: add `FALLBACK_EVENTS = frozenset({"escalation"})` next to `NOTIFY_EVENTS`.
- `api/app/services/owner_notifications.py`:
  - Store the SMS `body` on the trace record in `notify_owner`, so the callback path can reuse the text. It's the same text shown on the conversation page, which already has the deep link.
  - `_owner_emails(db, business_id) -> list[str]`: `User.email` where `role == "owner"`, filtered by `business_id`.
  - `_email_fallback(db, business, record) -> dict`: sends the email and returns the `fallback_*` fields. Subject: `"{business}: SMS alert failed - customer needs a callback"`. The body starts with the original alert text, then "We tried to text you at {to} but it didn't go through ({reason})." With no owner emails, it records `fallback_status="no_recipient"`. It never raises.
  - `notify_owner`: after the send, if `event in FALLBACK_EVENTS` and the status is `error`, `invalid_number` or `opted_out`, run the fallback and merge its fields into the record before `_record_on_conversation`.
  - `record_delivery_status`: when the new status is `failed` or `undelivered`, the entry's event is in `FALLBACK_EVENTS` and the entry has no `fallback_status`, load the business via `conv.business_id`, run the fallback and merge its fields into the rebuilt entry. The existing terminal-status guard plus the `fallback_status` check make Twilio retries idempotent. The conversation row lock is held across one short HTTP call; that's acceptable at pilot volume and noted in a comment.
  - New trace fields: `fallback_channel` (`"email"`), `fallback_to` (list of addresses), `fallback_status` (`sent | skipped_no_creds | no_recipient | error`), `fallback_error`, `fallback_at`.
  - Update the module docstring (it currently says only a webhook would catch async failures).
- `api/app/schemas/__init__.py` `OwnerNotificationRead`: add the `fallback_*` fields, all optional (schemaless source), with inline comments.
- `web/app/lib/api.ts` `OwnerNotification` type, and `web/app/app/inbox/[id]/page.tsx` Owner Alerts block: add a third line, "Fallback: emailed a@b.com - Sent / Failed (reason)", shown only when present.
- Docs: new `docs/email-setup.md` (Resend account, `notify.avansa.ai` DNS records at Namecheap, API key in `.env`/Railway, how to verify). Mark #34 done in `docs/BACKLOG.md` and note that #27 can now reuse `send_email`. Add a short CLAUDE.md stack note about email.

### Phase 3: Resend setup (split)

- **David:** sign up at resend.com and verify the account email. Log in to Namecheap in the same Chrome (including 2FA). At the end, create the API key and paste it into `api/.env` and Railway yourself, so the secret never passes through Claude's screenshots or transcript. Also set `EMAIL_FROM`.
- **Claude (Chrome):** add the `notify.avansa.ai` domain in Resend and read its DNS records, add them in Namecheap → Advanced DNS, confirm with `dig`, then click Verify in Resend.

## Tests (planned cases)

- `tests/test_email_service.py`, mocking `httpx` the same way `test_sms_service.py` does:
  - no creds → `skipped_no_creds` and no HTTP call
  - success → request payload and headers are correct, and the id is returned
  - non-2xx or network error → `status="error"`, no exception
- `tests/test_owner_notification_fallback.py` (parameterized):
  - callback status `failed` or `undelivered` on an escalation → email sent and `fallback_*` recorded
  - callback status `delivered`, `sent` or `queued` → no email
  - failed callback on a `lead` or `booking` alert → no email
  - duplicate or retried failed callback → exactly one email
  - send-time status `error`, `invalid_number` or `opted_out` → email; `sent` or `skipped_no_creds` → no email
  - no owner users → `no_recipient`
  - staff-role users and another business's owner are never emailed (tenant isolation)
  - email send error → recorded on the trace, no exception, SMS trace intact
- An API test showing `fallback_*` fields coming out of `GET /conversations/{id}`.

## Verification

1. `cd api && make test`, ruff, plus `cd web/app && pnpm typecheck`.
2. Local run without Resend creds: send a status callback with `MessageStatus=failed` for an escalation alert's sid (dev skips signature checks). The trace should show `fallback_status=skipped_no_creds`, and the conversation page should render the fallback line.
3. After Phase 3: send the same forged-failure callback locally with a real key and confirm the email lands in the owner inbox and appears in Resend's logs. Then trigger a real escalation in prod with Twilio trial limits still in place to reproduce the 30044 failure end to end.
