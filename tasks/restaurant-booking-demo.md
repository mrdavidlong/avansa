# Restaurant Booking Demo (branch `booking-demo`)

SMS-driven demo: the user texts Avansa, Avansa collects the booking details one
short question at a time, then places an AI phone call to the restaurant and
texts back the result with a Google Calendar link.

## Constraints

- Non-destructive: no change to prod inbound voice/SMS behavior. New code lives in
  `api/app/demo/`, routes under `/demo/*`, and is wired in with one `include_router` line.
- Conversation state is in memory, keyed by sender number (lost on restart; fine for a demo).

## Design

- **`api/app/demo/restaurant_booking.py`**: state, Claude turn planner, Places search,
  `place_call`, transcript extraction, calendar link.
- **`api/app/demo/router.py`**: `POST /demo/sms` (Twilio inbound SMS webhook, replies with TwiML)
  and `POST /demo/vapi/events` (Vapi status / end-of-call webhook).
- **`place_call(to_number, goal_prompt)`**: our voice pipeline is Vapi, so this calls Vapi
  `POST /call` with a *transient* Twilio phone number (our `TWILIO_FROM_NUMBER` + creds) and
  a transient assistant whose system prompt is `goal_prompt`. That makes Twilio place the
  call from our number and route it through Vapi without changing the number's configuration.
  Per-call server URL is `PUBLIC_BASE_URL/demo/vapi/events`.
- `DEMO_DIAL_OVERRIDE` replaces the dialed number. The real number is still logged and reported.
- After the call: Claude extracts `{booked, restaurant, date, time, partySize, name, notes}`
  from the transcript, and we text the user, adding a Google Calendar link if it was booked.

## Milestones

### Milestone 1: restaurant phone number in the text
- [x] Config: `PUBLIC_BASE_URL`, `DEMO_DIAL_OVERRIDE`, `GOOGLE_PLACES_API_KEY`, `DEMO_LLM_MODEL` (+ `.env.example`)
- [x] In-memory conversation state per sender
- [x] Claude turn planner: extract slots and ask one short question at a time
- [x] `place_call` via Vapi with a transient Twilio number and goal prompt
- [x] `DEMO_DIAL_OVERRIDE` handling (log + report the real number)
- [x] `/demo/vapi/events`: end-of-call → Claude extraction → SMS result
- [x] Google Calendar add-event link (America/Los_Angeles)
- [x] `/demo/sms` webhook + mount the router
- [x] Tests + lint; smoke test the conversation + transcript extraction with real Claude (live Vapi call not yet run: needs a number you control)
- [x] Commit "Milestone 1"

### Milestone 2: restaurant by name
- [x] Google Places (New) Text Search, biased to Bellevue, WA
- [x] Multiple locations → numbered list; user picks
- [x] Tests + lint; smoke test with real Claude + stubbed Places (live Places not run: GOOGLE_PLACES_API_KEY not in .env)
- [x] Commit "Milestone 2"

### Milestone 3: restaurant by type
- [x] Search by cuisine → top 3 with rating + address
- [x] User narrows the search or picks one, then continues as in M2
- [x] Tests + lint; smoke test with real Claude + stubbed Places (incl. "not X" exclusions)
- [x] Commit "Milestone 3"

### Wrap-up
- [x] Run steps, ngrok + Twilio webhook setup, env vars, sample texts (below)

## Running it

Env vars (`api/.env`): `ANTHROPIC_API_KEY`, `VAPI_API_KEY`, `TWILIO_ACCOUNT_SID`,
`TWILIO_AUTH_TOKEN`, `TWILIO_FROM_NUMBER` (already set), plus the new ones:
`PUBLIC_BASE_URL` (the ngrok URL), `GOOGLE_PLACES_API_KEY` (M2/M3), `DEMO_DIAL_OVERRIDE`
(your cell, for safe testing), and optionally `DEMO_LLM_MODEL` (default `claude-sonnet-5-5`).
If `VAPI_WEBHOOK_SECRET` is set, `/demo/vapi/events` requires it in `X-Vapi-Secret`.

1. `ngrok http 8000` (or your reserved domain) → set `PUBLIC_BASE_URL` to it.
2. `cd api && make dev`
3. Twilio Console → Phone Numbers → the `TWILIO_FROM_NUMBER` → Messaging →
   "A message comes in" → Webhook, POST, `<PUBLIC_BASE_URL>/demo/sms`.
   **This number's SMS webhook points at prod today** (`https://api.avansa.ai/api/v1/sms/inbound`).
   Note it and restore it after the demo; prod STOP handling is paused while it's repointed.
   Voice config is untouched; outbound calls don't need it.
4. Text the number. `reset` starts over. To share it, send people to `/personal_assistant`
   (`web/landing/personal_assistant.html`): its "Start texting" button (`sms:+18886188356`) and
   QR code start the thread from the full +1 number, which keeps iPhone replies in one thread.

Sample texts:
- M1: `Book a table at 425-555-1234`
- M2: `Book Din Tai Fung for 4 Saturday 7pm`
- M3: `find a good ramen place near Bellevue for 2 tonight`

Not yet verified live: a real Vapi outbound call with the transient Twilio number (first
run should use `DEMO_DIAL_OVERRIDE` = your cell), and real Places results (no key in `.env`).
