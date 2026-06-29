# Google Calendar Setup

This guide explains how to connect a Google Calendar to Avansa for bidirectional booking sync.

---

## What this enables

**Avansa → Google Calendar:** Every booking created, rescheduled, or cancelled in Avansa is immediately reflected in the connected Google Calendar.

**Google Calendar → Avansa:** Events moved or deleted directly in Google Calendar update Avansa bookings in real time (requires `WEBHOOK_URL` to be set and a push subscription to be active).

```
Avansa creates booking
        │
        ▼
Google Calendar API  →  event appears in business calendar

Business edits event in Google Calendar
        │
        ▼
Google sends push notification to WEBHOOK_URL/api/v1/integrations/google/calendar-webhook
        │
        ▼
Avansa updates booking (start/end time or status)
```

---

## Google Cloud Console setup (one-time)

You need a Google Cloud project with the Calendar API enabled and OAuth 2.0 credentials. This is done once per environment (local dev and production each get their own credentials).

### 1. Create or select a project

1. Go to [console.cloud.google.com](https://console.cloud.google.com)
2. Click the project selector (top-left, next to the Google Cloud logo)
3. Click **New Project**, give it a name (e.g. `avansa-dev`), and click **Create**
4. Make sure the new project is selected in the dropdown before proceeding

### 2. Enable the Google Calendar API

1. In the left sidebar, go to **APIs & Services → Library**
2. Search for **Google Calendar API**
3. Click on it and click **Enable**

### 3. Configure the OAuth consent screen

1. In the left sidebar, go to **APIs & Services → OAuth consent screen**
2. Choose **User type**:
   - **External** — if using personal Google accounts (most likely for testing)
   - **Internal** — if your organization uses Google Workspace and everyone signing in is in the same org
3. Click **Create**
4. Fill in the required fields:
   - **App name**: `Avansa` (or any descriptive name)
   - **User support email**: your email address
   - **Developer contact information**: your email address
5. Click **Save and Continue**
6. On the **Scopes** step, click **Add or Remove Scopes**
7. Search for `calendar.events` and select:
   - `https://www.googleapis.com/auth/calendar.events` — "See, edit, share, and permanently delete all the calendars you can access using Google Calendar"
8. Click **Update**, then **Save and Continue**
9. On the **Test users** step (only relevant if User type is External):
   - Click **Add Users**
   - Enter the Google account email(s) that will connect their calendar during testing
   - Click **Add**, then **Save and Continue**
10. Review the summary and click **Back to Dashboard**

> **Note:** While the app is in "Testing" mode, only the accounts listed as test users can complete the OAuth flow. If someone else tries, they'll see "Access blocked: app not verified." Add their account as a test user to unblock them.

### 4. Create OAuth 2.0 credentials

1. In the left sidebar, go to **APIs & Services → Credentials**
2. Click **Create Credentials → OAuth 2.0 Client ID**
3. For **Application type**, select **Web application**
4. Give it a name (e.g. `Avansa Web Client`)
5. Under **Authorized redirect URIs**, click **Add URI** and add:
   - For local development: `http://localhost:8000/api/v1/integrations/google/callback`
   - For production: `https://api.avansa.ai/api/v1/integrations/google/callback`
   
   You can add both at once. The URI must match exactly what your API server is configured to use.

6. Click **Create**
7. A dialog appears with your **Client ID** and **Client Secret** — copy both immediately (you can retrieve them again later from Credentials)

---

## Add to `api/.env`

```env
GOOGLE_CLIENT_ID=<your client id from Google Cloud Console>
GOOGLE_CLIENT_SECRET=<your client secret from Google Cloud Console>
GOOGLE_REDIRECT_URI=http://localhost:8000/api/v1/integrations/google/callback
```

For production, change `GOOGLE_REDIRECT_URI` to match the production API URL.

---

## WEBHOOK_URL — required for Google Calendar → Avansa sync

Google Calendar push notifications require a publicly reachable HTTPS endpoint. For local development, use ngrok.

### Install and start ngrok

```bash
brew install ngrok/ngrok/ngrok
ngrok config add-authtoken <your-ngrok-auth-token>
ngrok http 8000
```

Copy the `https://` forwarding URL (e.g. `https://abc123.ngrok-free.app`) and add it to `api/.env`:

```env
# ── Webhooks ──────────────────────────────────────────────────────────────────
# Public base URL of this API server, no trailing slash.
# Shared by Vapi tool-call server and Google Calendar push notifications.
# Local dev: set to your ngrok tunnel, e.g. https://abc.ngrok-free.app
# Production: set to the deployed API origin, e.g. https://api.avansa.ai
WEBHOOK_URL=https://abc123.ngrok-free.app
```

> The same `WEBHOOK_URL` is used by Vapi — one value covers both integrations.

**Without `WEBHOOK_URL`:** Avansa → Google Calendar sync still works (Avansa pushes to Google). Google Calendar → Avansa sync is inactive.

---

## Connect in the dashboard

1. Go to **Settings → Appointment Booking** and select **Book on a calendar**
2. Click **Connect Google Calendar**
3. Complete the Google OAuth consent flow (sign in, grant calendar access)
4. You are redirected back to the dashboard

On successful connection, Avansa automatically creates a push notification subscription if `WEBHOOK_URL` is set. The subscription ID and expiry are stored in the database. Subscriptions expire after ~7 days and are auto-renewed on each incoming notification.

---

## Video meetings (Google Meet)

When **Book on a calendar** is selected **and** Google Calendar is connected, an
**Enable video meeting** checkbox appears under the Calendar card in
**Settings → Appointment Booking**. It is **off by default**.

When enabled, every new booking that syncs to Google Calendar gets a Google
Meet room (Avansa attaches a `conferenceData.createRequest` to the event). The
Meet link is:

- attached to the Google Calendar event (visible in the invite), and
- shown as a **Join video meeting** link on the booking detail page in Avansa
  (stored on `bookings.meeting_url`).

Notes:

- This only works through Google Calendar — Google mints the Meet room. On the
  native scheduler (no Google connected) the toggle is hidden and ignored.
- The link is hidden once a booking is **cancelled** (its event, and the Meet
  room, are deleted).
- Toggling the checkbox affects **new** bookings only; existing events are not
  retro-fitted.

---

## Retry a failed sync

If a booking shows **Sync: error** (for example, the Google refresh token
expired and the integration auto-disconnected — see Troubleshooting), the
calendar event was never created. After you **reconnect Google Calendar**, open
the booking and click **Retry sync** on the booking detail page.

- If the event was never created, Retry sync creates it now (including the Meet
  link if video meetings are enabled).
- If the event already exists, Retry sync refreshes its title/description
  instead of creating a duplicate.
- Retry sync is blocked for cancelled bookings and returns a clear error if
  Google Calendar still isn't connected.

Under the hood this is `POST /api/v1/bookings/{id}/resync`.

---

## Publishing the app to production (stops the 7-day token expiry)

While the OAuth consent screen is in **Testing** status, Google issues refresh
tokens that **expire after 7 days**. When that happens, the next booking sync
fails with *"Google Calendar disconnected — reconnect to sync this booking to
your calendar,"* the booking is marked **Sync: error**, and Avansa drops the
integration (Settings shows "not connected"). Reconnecting fixes it for another
7 days — then it breaks again. The permanent fix is to publish the app.

> **Dev and prod are separate Google Cloud projects — publish each one.**
> Each environment has its own OAuth client (e.g. `avansa-dev` for local dev,
> `avansa-ai-prod` for production), and publishing status is per-project. So the
> 7-day expiry must be cleared in **whichever project that environment's
> `GOOGLE_CLIENT_ID` belongs to**:
> - **Local dev** uses the dev project's client (`api/.env`) → publish the
>   **dev** project (`avansa-dev`) to stop the expiry on localhost.
> - **Production** uses the prod project's client → publish the **prod** project
>   (`avansa-ai-prod`).
>
> Don't point local dev at the prod project's OAuth client to dodge this: it
> would force a `localhost` redirect URI and the prod client secret onto the
> production credentials, muddying verification and secret hygiene. Keep one
> OAuth client per environment and publish each.

1. Go to [console.cloud.google.com](https://console.cloud.google.com) and select
   the project that holds **that environment's** Calendar OAuth credentials
   (dev project for localhost, prod project for production).
2. Open **Google Auth Platform → Audience** (in older Console layouts this is
   **APIs & Services → OAuth consent screen**).
3. Under **Publishing status** you'll see **Testing**. Click **Publish app**.
4. Confirm **Push to production** in the dialog. Status changes to **In
   production**.
5. **Reconnect Google Calendar once** (Settings → Appointment Booking →
   Connect Google Calendar). The connection that was made while in Testing still
   holds a 7-day token; reconnecting after publishing issues a long-lived one.

Caveats:

- The `calendar.events` scope is a **sensitive** scope, so an unverified
  production app shows a *"Google hasn't verified this app"* warning during
  consent. For your own / pilot accounts, click **Advanced → Go to Avansa
  (unsafe)** to proceed — the token issued is still long-lived. Full
  **verification** (App verification / "Prepare for verification") is only
  needed to remove that warning for the general public; it is **not** required
  to stop the 7-day expiry.
- **Internal** user type (Google Workspace org-only apps) is never subject to
  the 7-day Testing expiry, so this step is only relevant for **External** apps.
- ⚠️ **Never click "Make internal" on the production project.** If the prod
  project is under a Google Workspace org, the Console offers a **Make internal**
  button — using it restricts OAuth to users *inside your org only*, which would
  **block every customer** from connecting their own Google Calendar. Production
  must stay **External**. ("Make internal" is greyed out on a personal-gmail dev
  project, so this footgun only exists on the Workspace-backed prod project.)

---

## Activate push subscription for existing integrations

If you connected Google Calendar before `WEBHOOK_URL` was configured, or before push notifications were implemented, run:

```bash
curl -X POST http://localhost:8000/api/v1/integrations/google/subscribe
```

Returns the channel ID and expiry timestamp. No re-authentication needed.

---

## Troubleshooting

| Symptom | Cause | Fix |
|---------|-------|-----|
| OAuth error "redirect_uri_mismatch" | Redirect URI in Cloud Console doesn't match `GOOGLE_REDIRECT_URI` | Add the exact URI to Credentials → Authorized redirect URIs in Cloud Console |
| "Access blocked: app not verified" | Consent screen in Testing mode and your Google account isn't a test user | Add your account as a test user in OAuth consent screen → Test users |
| Booking shows **Sync: error** "Google Calendar disconnected"; integration shows not connected | Refresh token expired (7-day Testing-mode limit) or was revoked | Reconnect Google Calendar, then **Publish app** to production so tokens stop expiring (see "Publishing the app"). Use **Retry sync** on the errored booking to push it to the calendar |
| Sync breaks again ~weekly | Consent screen still in **Testing** status | Publish the app to **In production** (see "Publishing the app to production") |
| **Enable video meeting** checkbox not visible | Google Calendar not connected, or booking mode isn't "Book on a calendar" | Select Book on a calendar and connect Google Calendar; the toggle appears under the Calendar card |
| Bookings appear in GCal but GCal edits don't sync back | `WEBHOOK_URL` not set or push subscription not active | Set `WEBHOOK_URL` and call `POST /api/v1/integrations/google/subscribe` |
| `push_config_json` is null in DB | Integration connected before push subscriptions were added | Call `POST /api/v1/integrations/google/subscribe` |
| 403 from Google on subscribe | Calendar API not enabled or scope missing | Enable Calendar API in Cloud Console; re-authenticate after adding the `calendar.events` scope |
| Ngrok URL changes, sync stops working | New ngrok URL not in `.env` | Update `WEBHOOK_URL`, restart API, call `/subscribe` again to register new URL with Google |
