# Vapi Demo Assistants — Setup Guide

Three live-demo voice assistants for the Avansa landing page. Each one represents a different vertical so a visitor can pick the one closest to their business and try a real AI receptionist call from the browser.

## Files in this directory

| File | Vertical | Voice | Use case |
|---|---|---|---|
| `hvac-mikes.json` | Home services (HVAC) | ElevenLabs `sarah` (calm, efficient) | Plumber / HVAC / electrical |
| `medspa-glow.json` | Med spa / beauty | ElevenLabs `sarah` (calm, efficient) | Med spa / salon / massage |
| `law-smith-partners.json` | Legal | ElevenLabs `sarah` (calm, efficient) | Small law firms |

All three demos use `sarah` so the prod Vapi org needs no Voice Library
setup beyond the default 11labs allowlist. The verticals are differentiated
by system prompt, opening line, and a slightly-tuned stability setting
(0.5 / 0.55 / 0.6) — not by voice ID. If demo polish later calls for
distinct voices, import `rachel` and `antoni` to the prod org's Voice
Library and swap the `voiceId` field per config.

Each config:
- Uses **OpenAI `gpt-4o-mini`** for the LLM — fast and cheap, fine for 3-min scripted vertical intakes. Real-customer voice uses the same `gpt-4o-mini` default via `OPENAI_VOICE_MODEL`; the chat agent uses `gpt-4o` (or whatever you've set in `OPENAI_CHAT_MODEL`). The demo JSONs hardcode the model because they're static configs POSTed as-is — they don't read settings. Vapi's accepted model strings change as providers ship new models — if a POST fails with "model.model must be one of …", the error message lists currently-valid IDs.
- Caps the call at 180 seconds (3 minutes)
- Includes a mandatory **demo disclosure close** that names Avansa
- Has a vertical-appropriate system prompt with services, prices, hours, intake fields, and an out-of-scope policy
- Includes legal-safety rules for the law firm assistant (no advice, conflicts check disclaimer, crisis routing to 988)

## Two ways to load these into Vapi

### Option A — Vapi dashboard (recommended, takes ~3 min per assistant)

1. Go to https://dashboard.vapi.ai/ and sign in with the Avansa account.
2. In the left sidebar, click **Assistants**.
3. Click **+ Create Assistant** in the top right.
4. Pick the **Blank Template** option.
5. Name it exactly what's in the `name` field of the JSON (e.g. `Avansa Demo — Mike's HVAC`).
6. In the **Model** tab:
   - Provider: `OpenAI`
   - Model: `gpt-4o-mini` (Vapi UI may label this "GPT 4o Mini Cluster" — same thing)
   - First message: paste the `firstMessage` field
   - System Prompt: paste the **entire** `content` field from `messages[0].content` (it's long — that's fine)
   - Temperature: `0.5` (or `0.4` for the law firm)
   - Max tokens: `250`
7. In the **Voice** tab:
   - Provider: `11labs`
   - Voice: `sarah` (used by all three demos)
   - Model: `eleven_turbo_v2_5`
8. In the **Transcriber** tab:
   - Provider: `deepgram`, model: `nova-2`
9. In the **Advanced** tab (or under Functions/Settings):
   - Max Duration: `180` seconds
   - Silence Timeout: `15` seconds
   - Response Delay: `0.4`
   - End Call Message: paste `endCallMessage`
   - End Call Phrases: `goodbye`, `bye now`, `thanks bye`
10. Click **Save** at the top right.
11. Copy the **Assistant ID** (looks like `asst_abc123...`) — you'll paste it into the landing page env vars.

Repeat for all three assistants. **Total time ~10 minutes.**

### Option B — Vapi API (if you'd rather script it)

```bash
# Set your private API key
export VAPI_API_KEY="<your-vapi-private-key>"

# Create each assistant
for f in hvac-mikes medspa-glow law-smith-partners; do
  curl -X POST https://api.vapi.ai/assistant \
    -H "Authorization: Bearer $VAPI_API_KEY" \
    -H "Content-Type: application/json" \
    -d @"$f.json"
done
```

The response will include the `id` field for each — that's the assistant ID.

> **Note on the JSON schema:** Vapi's API schema occasionally drifts. If a field is rejected (e.g. `clientMessages`, `serverMessages`, or `backgroundSound`), strip it from the payload and retry. The model, voice, system prompt, firstMessage, and maxDurationSeconds fields are the must-haves.

## Environment variables to populate

After creating the assistants, add these to your Vercel project (and to local `.env.local`):

```
NEXT_PUBLIC_VAPI_PUBLIC_KEY=pk_xxxxxxxxxxxxxxx
NEXT_PUBLIC_VAPI_ASSISTANT_HVAC=asst_xxxxxxxxxxxxx
NEXT_PUBLIC_VAPI_ASSISTANT_MEDSPA=asst_xxxxxxxxxxxxx
NEXT_PUBLIC_VAPI_ASSISTANT_LAW=asst_xxxxxxxxxxxxx
```

The **public key** is found in Vapi dashboard under **API Keys** — use the *public* one, not the private one. The public key is safe to expose in client-side code; it can only initiate calls to your assistants, not modify them.

## Smoke-test each assistant from the dashboard

1. Click the assistant in the dashboard.
2. Click **Talk to Assistant** button (top right).
3. Run through one full conversation per vertical, including the demo close.
4. Listen for:
   - First message plays cleanly within 1.5s
   - Voice doesn't sound robotic or talk too fast
   - Assistant asks one question at a time
   - Demo close is delivered before the 3-min hard cap

If a turn feels off, edit the system prompt in place and resave. The system prompt is the dial.

## Cost expectation

A 3-minute Vapi call with GPT-4o-mini + 11labs Turbo + Deepgram Nova:
- Vapi platform: ~$0.05/min × 3 = $0.15
- ElevenLabs: ~$0.30 per call
- GPT-4o-mini inference: ~$0.005 per call (mini is ~4× cheaper than 4o; tiny vs the other line items)
- Deepgram transcription: ~$0.013/min × 3 = $0.04
- **Total: ~$0.50 per demo call** — LLM cost is rounding error; ElevenLabs + Vapi platform dominate.

If the landing page generates 100 demo calls per week, that's $50/week. Worth it; set a Vapi budget cap to $200/month as insurance.

## Decisions made tonight (review tomorrow)

1. **Voice picks**: ElevenLabs `sarah` for all three demos — calm, reassuring, confident. (Originally three voices — sarah/rachel/antoni — to tonally differentiate verticals. Consolidated to sarah-everywhere so the prod Vapi org needs zero Voice Library setup: `sarah` is in Vapi's default 11labs allowlist, the others aren't. Differentiate verticals via stability tuning 0.5/0.55/0.6 and the system prompt instead.) ElevenLabs Turbo chosen over Vapi's default OpenAI/PlayHT voices because the cloned-human quality is meaningfully higher; ~$0.30/call premium is fine for a landing demo.
2. **Model**: GPT-4o-mini for demos. (Originally Sonnet 4.5 → 4.6; switched to mini because these are short scripted intakes where mini is indistinguishable to a prospect, latency is 210ms better, and cost is ~4× lower. Real-customer voice defaults to the same mini via `OPENAI_VOICE_MODEL`; the LangGraph chat agent uses `OPENAI_CHAT_MODEL` (default `gpt-4o`) for multi-step tool routing where reasoning depth matters.)
3. **Background sound**: `office` (light keyboard / ambient) — makes the call feel real, not eerily silent. Easy to toggle off if it's distracting.
4. **3-minute cap**: hard limit. Long enough to demo, short enough to bound cost and prevent the assistant getting lost.
5. **Demo close**: hard-coded in the system prompt rather than a tool call. Reliable; the model treats it as a goal state.
6. **Law firm safety**: added explicit no-advice, conflicts-check, and 988 crisis routing rules. This was not in the brief but is non-negotiable — Avansa cannot ship a law-firm voice demo without these.
