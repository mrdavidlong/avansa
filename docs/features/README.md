# Feature guides

One page per shipped feature: **what it does, who it's for, how people use it,
and how it works underneath**. Start here when you need to understand a
feature end to end, as a new engineer, a reviewer, or Claude picking up work.

The other docs slice the product by layer rather than by feature, so one
feature's story ends up spread across them:

| Doc | Answers | Lifetime |
|---|---|---|
| **features/** (this folder) | "How does Contacts work, start to finish?" | Living: updated with every change to the feature |
| [PRD.md](../PRD.md) | What's in scope and why, trust rules, non-goals | Living |
| [ARCHITECTURE.md](../ARCHITECTURE.md) | Every component, table and endpoint, in one place | Living |
| [OPERATIONS.md](../OPERATIONS.md) | Setup steps, runbooks, logs | Living |
| [plans/](../plans/) | What we decided to build and why, milestone by milestone | Frozen once shipped (a record, not a manual) |
| [BACKLOG.md](../BACKLOG.md) | Known gaps and follow-ups, with priority | Living |

A feature page links out to those rather than repeating them. Where they
disagree, the code wins. Fix the doc in the same PR.

## Features

| Feature | Page | Status |
|---|---|---|
| Contacts: list, spam filtering, lead outcomes, CSV import and export, merge, customer email, email campaigns | [contacts.md](contacts.md) | Live. Customer email and campaigns are off until Resend is set up |
| Live transfer: put an emergency caller through to the team, live | [live-transfer.md](live-transfer.md) | Built, off everywhere until a real-call re-test |
| Texts to customers: "your appointment moved" texts when the business moves a booking | [customer-texts.md](customer-texts.md) | Live |
| Services & pricing: the list the AI quotes from, with a note on what each price covers | [services.md](services.md) | Live |
| Test Lab: an AI customer tests the web chat agent and compares two versions before a merge | [test-lab.md](test-lab.md) | Built; runs on a laptop, web chat only |

Features shipped before this folder existed (booking modes, escalation,
sentiment, the knowledge base, team invites) are documented in
[SYSTEM_OVERVIEW.md](../SYSTEM_OVERVIEW.md) and [ARCHITECTURE.md](../ARCHITECTURE.md).
Each gets a page here the next time it changes.

## Writing a feature page

Write it in the PR that ships the feature, and update it in every PR that
changes the feature. Use these sections and skip any that don't apply:

1. **What it is**: two or three sentences, plus what's live and what's off.
2. **Who it's for and why**: the owner's problem, in their words.
3. **How people use it**: the user flows, step by step, as the owner sees the screen.
4. **How it works**: a diagram, the rules that matter, data model, key files, background jobs, API.
5. **Guardrails**: tenant isolation, permissions, consent, what the AI may and may not do.
6. **Setup and operations**: env vars and the runbook link.
7. **Known limits**: links to BACKLOG items.
8. **Tests**: where they are and what they cover.
9. **History**: the plan and PRs.

Write for someone new to the codebase and to home-services businesses. Name
the file and function for each rule, so a reader can jump to the code.
