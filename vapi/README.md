# Vapi Demo Assistants — Setup Guide

Three live-demo voice assistants for the Avansa landing page. Each one represents a different vertical so a visitor can pick the one closest to their business and try a real AI receptionist call from the browser.

## Files in this directory

| File | Vertical | Voice | Use case |
|---|---|---|---|
| `hvac-mikes.json` | Home services (HVAC) | ElevenLabs `sarah` (calm, efficient) | Plumber / HVAC / electrical |
| `medspa-glow.json` | Med spa / beauty | ElevenLabs `rachel` (warm, polished) | Med spa / salon / massage |
| `law-smith-partners.json` | Legal | ElevenLabs `antoni` (professional, calm) | Small law firms |

Each config:
- Uses Claude Sonnet 4.5 for the LLM (set `temperature: 0.4–0.5` to keep replies grounded)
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
   - Provider: `Anthropic`
   - Model: `claude-sonnet-4-5` (if not listed, pick the newest Claude Sonnet)
   - First message: paste the `firstMessage` field
   - System Prompt: paste the **entire** `content` field from `messages[0].content` (it's long — that's fine)
   - Temperature: `0.5` (or `0.4` for the law firm)
   - Max tokens: `250`
7. In the **Voice** tab:
   - Provider: `11labs`
   - Voice: pick `sarah` / `rachel` / `antoni` per the table above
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

A 3-minute Vapi call with Claude Sonnet + 11labs Turbo + Deepgram Nova:
- Vapi platform: ~$0.05/min × 3 = $0.15
- ElevenLabs: ~$0.30 per call
- Claude inference: ~$0.02 per call
- Deepgram transcription: ~$0.013/min × 3 = $0.04
- **Total: ~$0.50 per demo call**

If the landing page generates 100 demo calls per week, that's $50/week. Worth it; set a Vapi budget cap to $200/month as insurance.

## Decisions made tonight (review tomorrow)

1. **Voice picks**: chose ElevenLabs over Vapi's default OpenAI/PlayHT voices because the cloned-human quality is meaningfully higher and we're putting these in front of investors. ~$0.30/call premium is fine for a landing page demo.
2. **Model**: Sonnet 4.5 (not Haiku) — these are short calls with high signal, Sonnet's reasoning on intake flow is worth the cost.
3. **Background sound**: `office` (light keyboard / ambient) — makes the call feel real, not eerily silent. Easy to toggle off if it's distracting.
4. **3-minute cap**: hard limit. Long enough to demo, short enough to bound cost and prevent the assistant getting lost.
5. **Demo close**: hard-coded in the system prompt rather than a tool call. Reliable; the model treats it as a goal state.
6. **Law firm safety**: added explicit no-advice, conflicts-check, and 988 crisis routing rules. This was not in the brief but is non-negotiable — Avansa cannot ship a law-firm voice demo without these.
