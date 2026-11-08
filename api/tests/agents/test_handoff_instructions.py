"""Guards on the handoff_to_human selection instructions.

These are prompt tests, not behaviour tests — they assert the *wording* the model
is given, on both channels. That matters because the instruction lives in two
places: chat reads the tool's docstring (LangGraph turns it into the tool's JSON
schema), while voice reads a hand-written description in the Vapi assistant
payload. The two drifting apart means the phone and the widget escalate on
different rules.

Background: the original wording on both sides began "the customer is upset",
an emotional state rather than an unmet need, so a customer saying only "I am
not happy" was escalated before the agent had learned what was wrong — costing
them a business day of waiting for a request the agent could have booked in the
same conversation.
"""

from __future__ import annotations

import pytest

from app.agents.tools.messaging import handoff_to_human


def _docstring() -> str:
    """The tool's description as LangGraph sends it to the chat model."""
    # @tool wraps the function; .description is what lands in the JSON schema.
    return (handoff_to_human.description or "").lower()


def test_chat_docstring_requires_a_failed_attempt_not_just_emotion() -> None:
    """Being upset alone must not be sufficient grounds to escalate."""
    doc = _docstring()
    assert "already tried and failed" in doc, "escalation should require an unmet need, not a mood"
    assert "not merely because they expressed unhappiness" in doc


def test_chat_docstring_tells_the_agent_to_ask_first() -> None:
    """An explicit negative instruction — the positive list alone wasn't enough."""
    doc = _docstring()
    assert "do not escalate" in doc
    assert "ask what is going on first" in doc


def test_chat_docstring_still_allows_genuine_escalations() -> None:
    """Guard against over-tightening: the real triggers must survive."""
    doc = _docstring()
    for trigger in ("complaint about past work", "out of scope", "speak to a person"):
        assert trigger in doc, f"lost a legitimate escalation trigger: {trigger}"


def test_chat_docstring_covers_a_callback_request() -> None:
    """Regression: a customer asking for a callback must escalate too.

    Found in production 2026-09-27 — a phone customer said "can you have
    someone call me back to discuss more details?" and the agent replied in
    prose ("sure, I'll have someone reach out") without calling the tool, so
    nothing was recorded and the Inbox never flagged it. "Asks to speak to a
    person" alone doesn't cover this — the customer is already mid-call with
    someone, so a callback request is the phone equivalent, not a rewording.
    """
    doc = _docstring()
    assert "callback" in doc


def test_chat_tool_requires_a_trigger_value() -> None:
    """trigger is a required, closed enum — never free text.

    It is the field the Inbox filters and counts on, so it must not degrade to
    a loose string the way `reason` deliberately does.
    """
    args = handoff_to_human.args
    assert args["trigger"]["enum"] == ["customer_requested", "agent_judgment", "emergency"]
    assert "trigger" in handoff_to_human.tool_call_schema.model_fields
    assert handoff_to_human.tool_call_schema.model_fields["trigger"].is_required()


@pytest.mark.parametrize(
    "phrase",
    [
        "already tried and failed",
        "asks to speak to a person",
        "callback",
        "do not",
        "ask what is going on first",
    ],
)
def test_vapi_description_matches_the_chat_rules(phrase: str) -> None:
    """Voice must escalate on the same rules as chat.

    The Vapi tool schema carries its own hand-written description
    (agent_config_service.py), so a change to the docstring alone would fix the
    widget and leave the phone agent on the old, looser rule.
    """
    from app.agents.config import agent_config_service as svc

    source = svc.__file__
    with open(source, encoding="utf-8") as f:
        text = f.read().lower()

    # Narrow to the handoff_to_human tool definition block — from its "name"
    # key to the closing bracket of the tools list it's the last entry in.
    # A fixed-character-count slice was tried twice before and needed
    # bumping each time the description grew (1200 -> 2100 chars); slicing
    # to a real structural boundary instead means it never needs bumping again.
    start = text.index('"name": "handoff_to_human"')
    end = text.index("\n            ]", start)
    block = text[start:end]
    assert phrase in block, f"Vapi handoff description is missing: {phrase}"


def test_chat_docstring_tells_the_agent_to_ask_for_contact_info_first() -> None:
    """Regression: a handoff on a brand-new conversation left "Unknown
    customer" in the Inbox with nothing to call back — the tool now accepts
    optional customer_name/customer_phone, but only if the docstring actually
    tells the agent to collect them (and never block the escalation on it).
    """
    doc = _docstring()
    assert "customer_name" in doc and "customer_phone" in doc
    assert "only" in doc and "already" in doc, "must be conditioned on not already on file"
    assert "never" in doc, "must say not to block/delay the escalation over this"
    assert "customer_name" in handoff_to_human.tool_call_schema.model_fields
    assert "customer_phone" in handoff_to_human.tool_call_schema.model_fields
    # Optional: must never gate the escalation itself.
    assert not handoff_to_human.tool_call_schema.model_fields["customer_name"].is_required()
    assert not handoff_to_human.tool_call_schema.model_fields["customer_phone"].is_required()


def test_vapi_schema_mirrors_the_contact_info_fields() -> None:
    """Voice must be able to pass the same optional fields as chat.

    Regression guard for the same drift risk as the trigger enum below: a
    change to the docstring alone would fix the widget and leave the phone
    agent unable to record a callback name/number at all.
    """
    from app.agents.config import agent_config_service as svc

    source = svc.__file__
    with open(source, encoding="utf-8") as f:
        text = f.read()

    start = text.index('"name": "handoff_to_human"')
    end = text.index("\n            ]", start)
    block = text[start:end]
    assert '"customer_name"' in block
    assert '"customer_phone"' in block
    # Still optional — a required contact field would block escalation when
    # the customer declines to give their name/number.
    assert '"required": ["reason", "trigger"]' in block


def test_vapi_schema_also_requires_a_trigger_value() -> None:
    """The Vapi tool schema must carry the same closed enum as chat.

    Regression guard: chat reads handoff_to_human's docstring/args; voice reads
    this hand-written schema. Adding `trigger` to one and not the other would
    let the phone agent escalate with no trigger at all.
    """
    from app.agents.config import agent_config_service as svc

    source = svc.__file__
    with open(source, encoding="utf-8") as f:
        text = f.read()

    start = text.index('"name": "handoff_to_human"')
    end = text.index("\n            ]", start)
    block = text[start:end]
    assert '"customer_requested", "agent_judgment"' in block
    assert '"required": ["reason", "trigger"]' in block
