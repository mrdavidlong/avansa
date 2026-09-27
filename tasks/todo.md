# Todo — split sentiment from "needs human follow-up"

Plan: `~/.claude/plans/how-about-making-the-purrfect-puffin.md`

Sentiment drops to three labels (`positive | neutral | negative`); "needs a human"
becomes its own filterable, resolvable state on the conversation, written by the
existing `handoff_to_human` tool.

## Step 1 — sentiment: drop `frustrated`
- [x] `api/app/agents/sentiment.py`: 3-value Literal, rewritten prompt, `prompt_version`
- [x] `web/app/lib/sentiment.ts`: 3 entries, drop the `actionable` flag
- [x] `web/app/app/inbox/page.tsx`: legend copy
- [x] `api/app/schemas/__init__.py`: label comment

## Step 2 — migration + model
- [x] `make revision m="add conversation escalation fields"`, review autogen
- [x] 4 columns on `conversations` + index on `escalation_status`
- [x] `Conversation` model fields

**→ CHECKPOINT 1 — reached 2026-09-26. 473 tests pass; migration round-trips.**

## Extra (requested mid-checkpoint, 2026-09-26)
- [x] Rename `PROMPT_VERSION` → `SENTIMENT_PROMPT_VERSION` (disambiguate from concierge.j2)
- [x] Eager sentiment scoring at end-of-call (`vapi.py`, outside the `if conv.lead_id:` block)
  - found + fixed a real bug via TDD: expired `updated_at` after the status-close
    flush raised `MissingGreenlet`; fixed with a targeted `db.refresh(conv,
    attribute_names=["updated_at"])`. See tasks/lessons.md L19 addendum.
- [x] docs/BACKLOG.md: removed the now-shipped "eager scoring" item; annotated
      the column-promotion item as deferred (tie it to the Overview KPI tile)
- [x] 475 tests pass (473 + 2 new webhook tests)

## Step 3 — the tool writes the escalation
- [x] `handoff_to_human` gains `trigger`, writes the columns, guards non-UUID conv id
- [x] Vapi tool schema in `agent_config_service.py` kept in step
- [ ] redeploy prod Vapi assistants — **BLOCKED on checkpoint 2 approval**

## Step 4 — API
- [x] schemas: 4 fields on `ConversationRead`, new `ConversationUpdate`
- [x] `GET /conversations?escalation_status=`
- [x] `PATCH /conversations/{id}`

**→ CHECKPOINT 2 — reached 2026-09-26. 488 tests pass (482 + 6 new). Vapi redeploy still pending explicit go-ahead.**

## Step 5 — UI
- [x] `lib/api.ts` types + methods
- [x] inbox list: badge, "Needs human" filter, drop dead `escalated` branch
- [x] inbox detail: banner + "Mark handled" server action

**→ CHECKPOINT 3 — reached 2026-09-26. 488 backend tests pass; web typecheck clean.**

## Step 6 — tests
- [ ] extend `tests/agents/test_sentiment.py`
- [ ] new `tests/agents/test_handoff_to_human.py`
- [ ] extend `tests/test_api_conversations.py` (the `frustrated` assertion must change)

## Step 7 — docs + backlog
- [ ] `docs/ARCHITECTURE.md`, `docs/ARCHITECTURE_DETAILS.md`
- [ ] `docs/BACKLOG.md`: retire #16 parts; add reviewer pass, agent-tuning dimension, `escalated_at` caveat

## Step 6 — tests
- [x] extend `tests/agents/test_sentiment.py` (done inline with Step 1)
- [x] new `tests/agents/test_handoff_to_human.py` (done inline with Step 3)
- [x] extend `tests/test_api_conversations.py` (done inline with Step 4)
- [x] new `tests/test_api_vapi.py` cases for eager end-of-call scoring (extra work)

## Step 7 — docs + backlog
- [x] `docs/ARCHITECTURE.md`: rewrote "Conversation sentiment" (3 labels), added
      "Conversation escalation" section, updated version-status table + testing stance
- [x] `docs/ARCHITECTURE_DETAILS.md`: rewrote §3b, added §3c, updated data-model
      diagram, `handoff_to_human` tool writeup, file index, TOC
- [x] `docs/BACKLOG.md`: item #16 marked shipped (noting 2 scope differences from
      original design — no `escalated_at`, no Leads-list surface); removed the
      stale label-boundary eval item; marked "prompt version" + "eager end-of-call"
      items shipped; added the post-hoc reviewer pass and agent-tuning-dimension
      items (both explicitly deferred per the user's request)

## Blocked — needs explicit approval
- [ ] **Vapi prod redeploy** (`make deploy-vapi` against `.env.prod`) — blocked by
      the auto-mode classifier as a production deploy action. Tool schema for
      `handoff_to_human` gained a required `trigger` field; every live phone
      assistant is running the OLD schema (no `trigger`) until this runs. Chat
      is unaffected (renders fresh per request). Run manually:
      `cd api && set -a && . ./.env.prod && set +a && uv run make deploy-vapi`
      then diff live `GET https://api.vapi.ai/assistant/{id}` against
      `render_vapi_assistant(...)` per business.

## Final state (2026-09-26)
- 488 backend tests pass (started at 473 pre-checkpoint-1 baseline + 15 new)
- `web/app` typecheck clean
- Migration `49b9087bedef` verified round-trip (up/down/up) against real Postgres
- Lint: no NEW ruff errors introduced (baseline 385→383 after this branch); no
  NEW format violations; ESLint not configured in this repo (pre-existing gap)

---

# Deploy pipeline: auto-deploy + migration gate + CI (2026-09-27)

Plan: `~/.claude/plans/how-about-making-the-purrfect-puffin.md` (overwrote the
earlier sentiment/escalation plan in the same file — different task).

Triggered by a real incident: pushed code querying new columns before the
matching migration ran on prod; nothing tied a Railway deploy to `alembic
upgrade head`. Fixed live (`make migrate-prod`); this is the "make it
structurally impossible to repeat" follow-up.

- [x] `api/railway.json` — `deploy.preDeployCommand: ["uv run alembic upgrade head"]`
- [x] `.github/workflows/ci.yml` — two jobs (api: pytest on 3.12; web: tsc),
      deliberately excludes `test_api_chat.py` (real LLM calls) and
      ruff/mypy/pnpm-lint (pre-existing debt, would start CI red)
- [x] `docs/BACKLOG.md` — dated item for the railway.json → Infrastructure as
      Code migration (before 2026-12-01); dated item for the test_api_chat.py
      CI exclusion; updated the existing lint-debt item to reflect CI's
      narrower-than-full scope
- [x] `docs/PRODUCTION_SETUP.md` / `docs/OPERATIONS.md` — migrations
      documented as automatic-on-deploy now; `make migrate-prod` reframed as
      the manual/break-glass path

## Still needs the user (no Railway API access from here)
- [ ] Confirm Railway's service settings actually have auto-deploy-on-push
      enabled (this session's evidence strongly suggests yes, unverified)
- [ ] After first deploy with `railway.json`: check Build/Deploy logs for the
      pre-deploy `alembic upgrade head` step actually running
- [ ] After `ci.yml` has run once on GitHub: enable Railway's "Wait for CI"
      toggle in service settings (only appears once a workflow has run)
