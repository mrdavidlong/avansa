Chat Widget (DONE)
Agent Runtime (DONE)
Lead Page (DONE)
RAG ingestion + retrieval — needed for agent quality; without it the chat widget gives generic answers
Vapi phone webhook → lead creation — proves voice-to-booking end-to-end
Owner SMS notification on auto-book — delivers the new auto-book promise
Missed-call SMS recovery (Twilio) — the headline feature for the landing page
Weekly recovered-revenue email — the value-prove for retention
Google Calendar adapter — for pilots that have it
Dashboard polish — Inbox detail, lead drawer, booking edit forms

Returning-customer continuity (V1.5) — phone number as the durable identity key for BOTH webchat and phone. When the agent has the caller's phone (caller ID on phone; asked in-chat on webchat), look up the business-scoped Customer's open lead + active booking and link them onto the current conversation (conversation.customer_id / lead_id) so reschedule/cancel work across sessions. Yields many-conversations → one lead/booking. Hybrid memory: full replay within a live session, summary + lead/booking state for a phone-identified return (no verbatim transcript replay). Gate booking access behind a lightweight verification (name-on-file match) — phone-only lookup is weak auth (CLAUDE.md §3). Browser localStorage conversation-resume is optional/deferred, keyed per businessId, 7-day window — not the backbone. Touch points: lead_tools.py:82 (extend match or add identify_customer tool), graph.py:87/271, vapi.py:163/235, concierge.j2, web/app/app/widget/page.tsx:49. Tests: extend tests/agents/test_booking_tools.py + a lookup/identify test. See deep-dive: docs/ARCHITECTURE_DETAILS.md §2 (Conversation State & Agent Memory).