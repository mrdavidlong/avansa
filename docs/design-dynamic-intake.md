# Design note — Dynamic (per-service) intake questions

**Status: proposed, not built.** How an owner would configure different intake
questions per service, and how the agent would ask them and store the answers.
Companion to the "Dynamic intake per service" row in
[ARCHITECTURE.md](ARCHITECTURE.md) and [BACKLOG.md](BACKLOG.md) #3.

---

## How intake works today

Two independent mechanisms — and only one of them is wired:

1. **Agent-level questions (wired).** `agents.intake_instructions` — free text, one
   question per line, edited in Settings → Concierge Agent. When set it **replaces**
   the whole default intake block in `concierge.j2`; when blank, a default numbered
   list is used (branching on booking mode). It's a *single global list* for the
   business, regardless of which service the customer wants.
2. **Per-service questions (dormant).** `service_catalog_items.intake_schema_json` =
   `{"questions": ["skin_concerns", "sensitivity", …]}` — **short keys only**,
   seeded for demo data but **read by nothing**, and with **no UI** to edit it.
3. **Where answers land.** `update_lead_intake` shallow-merges an
   **LLM-invented** dict (e.g. `{"skin_concerns": "acne"}`) into `leads.intake_json`.
   The keys aren't validated against any schema — the model picks them.

So the gap is: (a) no way for an owner to set per-service questions, (b) nothing
injects them into the prompt, and (c) no deterministic link between a question, the
key it's stored under, and the schema.

## What "good" looks like

For a med spa: a **Botox** booking should ask "which area?" and "pregnant or
nursing?"; a **facial** should ask "what are your skin concerns?" and "any
sensitivities?". The owner configures this per service, the agent asks the right
questions once it knows the service, and each answer lands in a predictable slot on
the lead so it can later map to a CRM.

## The core UX question: how does an owner define a question?

The crux is the relationship between the **question the customer hears** ("Could you
share your skin concerns?") and the **key the answer is stored under**
(`skin_concerns`). Three models:

| Model | Owner types… | Key comes from… | Pros | Cons |
|---|---|---|---|---|
| **A. Key-first** | a variable name: `skin_concerns` | the owner | Stable keys for CRM mapping | Owner writes cryptic snake_case; the **agent has to invent the phrasing**, so wording drifts and can be awkward |
| **B. Question-first, auto-key** | the natural question: "What skin concerns…?" | auto-slugged from the question | Easiest — owners think in questions, not variables; phrasing is exactly what they wrote | Auto-key can be ugly/unstable; editing the question could change the key and break CRM mapping |
| **C. Both (explicit)** | question **and** key (+ type) | the owner | Maximum control; matches CRM tools | More fields to fill; overwhelming for a non-technical owner |

**Industry reference — GoHighLevel.** Every GHL custom field has a **label**, a
**unique key**, and a **data type** (text, text-area, number, date, dropdown,
multi-select, checkbox, radio); form answers write into the field by key, and the
key locks after creation so downstream mappings don't break. That's essentially
Model C — but note GHL is a CRM form builder aimed at operators who *do* think in
fields. Our owner is a busy HVAC/med-spa operator configuring an AI receptionist,
so raw Model C is likely too heavy as the default.

## Recommendation: **question-first with an auto-key, key/type behind "Advanced"**

A hybrid that defaults to Model B and progressively discloses Model C:

- **Default (what 90% of owners see):** one text box per question — they type the
  natural question ("What skin concerns would you like to address?"). We
  auto-generate a stable key (`skin_concerns`) and show it read-only underneath.
- **Advanced (collapsible):** let power users override the **key** (so it matches
  their CRM field) and pick a **type** (`text` default; `single-select` /
  `multi-select` with options; `number`; `date`). The key **freezes once saved**
  (GHL's rule) so edits to the question text never silently break the stored key.
- **Required toggle** per question.

This gives the easy path (type a question, done) *and* the flexibility (stable keys
+ types for structured capture and CRM mapping) without forcing every owner through
it. It's the same pattern Typeform/Airtable/GHL converge on: humans author labels,
machines manage keys, experts can override.

**Why this also solves "how do we combine `skin_concerns` with the spoken
question."** In this model the schema stops being bare keys and becomes objects:

```json
// service_catalog_items.intake_schema_json
{ "questions": [
    { "key": "skin_concerns", "label": "What skin concerns would you like to address?",
      "type": "text", "required": true },
    { "key": "sensitivity", "label": "Any known skin sensitivities or allergies?",
      "type": "text", "required": false }
] }
```

The prompt injects the **label** (the exact question to ask) and tells the agent to
save each answer under the matching **key** via `update_lead_intake`. So the agent
asks the human sentence and stores under the machine key — a **deterministic**
mapping, no guessing. (The bare-key schema today would force the agent to invent
both the phrasing *and* the key, which is exactly the fragility we're removing.)

## How per-service merges with the agent-level list

Make them **additive, not competing:**

```
Global intake (agents.intake_instructions or the default)
   → name, phone, service, urgency, general details
        │  once the customer names a service …
        ▼
Per-service questions (that service's intake_schema_json)
   → asked as follow-ups, in order
```

- **Global first, service-specific after** the service is known (the agent already
  learns the service early via `create_lead`).
- **Dedupe by key / intent** — if a per-service question overlaps a global one, the
  more specific service question wins; the agent shouldn't ask twice.
- **Prompt shape:** render a small per-service map ("If the service is *Facial*,
  also ask: …") so the single system prompt covers every service without being
  re-rendered mid-call. (The prompt is already re-rendered each chat turn, but
  service isn't reliably known until the customer says it, so a static per-service
  map is simpler and robust for both chat and voice.)

## Effort and risk — and a recommendation about timing

**This is not a small change.** It spans:

- **Data model** — `intake_schema_json` shape changes from `["key"]` to
  `[{key,label,type,required,options?}]`. Needs a backfill/migration (or dual-shape
  handling), touching seed data too.
- **Services settings UI (the bulk of the work)** — a per-service question editor:
  add/reorder/remove rows, the question box, the Advanced key/type/options, the
  required toggle. Real frontend work with its own validation and tests.
- **Services API** — accept, validate, and persist the richer schema.
- **Prompt rendering** — `_load_config` + `render_system_prompt` + `concierge.j2`:
  inject per-service questions, reconcile with `intake_instructions`, keep it sane
  for both chat and voice. **This is the core system prompt** — the highest-blast-
  radius file in the product.
- **Answer storage** — steer `update_lead_intake` keys to the schema keys.
- **Tests** — golden/regression coverage so intake and booking don't regress.

Realistic estimate: **~3–6 days** for a solid version, most of it in the UI editor
and the prompt integration. The prompt work is the **regression-prone** part: a
subtle change there can make the agent ask odd questions, skip intake, or stumble on
booking — visible in *any* live demo.

**Rollout recommendation — don't rush this next to a live demo.** Two safer paths:

1. **Design-first.** The design above (the label/key/type model, the deterministic
   key-mapping, the additive merge with `intake_instructions`, the GHL comparison)
   is complete enough to review and align on before any code — with zero risk to a
   working demo.
2. **Ship a tiny additive slice.** Gate it so it can't touch existing behavior: only
   inject per-service questions when a service's schema is non-empty *and* a new
   per-business opt-in is on (default **off**), so every current business is
   byte-for-byte unaffected. Land it when there's time to test the prompt changes,
   not right before a demo.

The prompt is the heart of the product; protect it before a demo. Settle the design
first; ship it deliberately later.
