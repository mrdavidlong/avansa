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
| Bookings appear in GCal but GCal edits don't sync back | `WEBHOOK_URL` not set or push subscription not active | Set `WEBHOOK_URL` and call `POST /api/v1/integrations/google/subscribe` |
| `push_config_json` is null in DB | Integration connected before push subscriptions were added | Call `POST /api/v1/integrations/google/subscribe` |
| 403 from Google on subscribe | Calendar API not enabled or scope missing | Enable Calendar API in Cloud Console; re-authenticate after adding the `calendar.events` scope |
| Ngrok URL changes, sync stops working | New ngrok URL not in `.env` | Update `WEBHOOK_URL`, restart API, call `/subscribe` again to register new URL with Google |
