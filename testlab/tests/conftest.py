"""Builders shared by the lab's unit tests. Nothing here calls a model or a server."""

from __future__ import annotations

from typing import Any

from testlab.record import Change, EndState, Record, Turn

BOOKING_ID = "b-1"


def booking(
    start: str, status: str = "scheduled", phone: str = "+14255550142", **extra: Any
) -> dict[str, Any]:
    """One saved booking row, as the connector exposes it."""
    return {
        "id": extra.pop("id", BOOKING_ID),
        "status": status,
        "start_time": start,
        "customer_phone": phone,
        **extra,
    }


def make_record(
    *,
    bookings: list[dict[str, Any]] | None = None,
    escalation: dict[str, Any] | None = None,
    agent_lines: list[str] | None = None,
    changes_per_turn: list[list[Change]] | None = None,
    invalid_reason: str | None = None,
) -> Record:
    """A finished run with just the parts a test cares about."""
    agent_lines = agent_lines or ["Hello"]
    changes_per_turn = changes_per_turn or [[] for _ in agent_lines]
    turns = [
        Turn(index=index + 1, customer=f"line {index + 1}", agent=[line], changes=changes)
        for index, (line, changes) in enumerate(zip(agent_lines, changes_per_turn, strict=True))
    ]
    return Record(
        run_id="test-main-1",
        scenario_id="books_ac_repair",
        business="hvac_calendar",
        version="main",
        commit="abc123",
        business_id="biz-1",
        conversation_id="conv-1",
        started_at="2026-12-14T10:00:00-08:00",
        turns=turns,
        end_state=EndState(bookings=bookings or [], escalation=escalation or {}),
        invalid_reason=invalid_reason,
    )
