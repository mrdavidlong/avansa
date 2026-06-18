"""Tests for deterministic web-chat availability refinement detection."""

from __future__ import annotations

from types import SimpleNamespace

from app.agents.graph import _availability_refinement_from_message


def _conversation_with_slots():
    return SimpleNamespace(
        state_json={
            "last_offered_slots": [
                {
                    "service_name": "Furnace Repair",
                    "local_start_time": "8:00 AM",
                },
                {
                    "service_name": "Furnace Repair",
                    "local_start_time": "8:30 AM",
                },
            ]
        }
    )


def test_availability_refinement_detects_latest_followup() -> None:
    assert _availability_refinement_from_message("what's the latest?", _conversation_with_slots()) == (
        "Furnace Repair",
        "what's the latest?",
    )


def test_availability_refinement_detects_date_followup() -> None:
    assert _availability_refinement_from_message("how about Tuesday?", _conversation_with_slots()) == (
        "Furnace Repair",
        "how about Tuesday?",
    )


def test_availability_refinement_detects_unoffered_exact_time() -> None:
    assert _availability_refinement_from_message("do you have 4pm?", _conversation_with_slots()) == (
        "Furnace Repair",
        "do you have 4pm?",
    )


def test_availability_refinement_detects_bare_unoffered_exact_time() -> None:
    assert _availability_refinement_from_message("how about 5pm?", _conversation_with_slots()) == (
        "Furnace Repair",
        "how about 5pm?",
    )


def test_availability_refinement_ignores_offered_exact_time_acceptance() -> None:
    assert _availability_refinement_from_message("8am works", _conversation_with_slots()) is None


def test_availability_refinement_ignores_clear_slot_acceptance() -> None:
    assert _availability_refinement_from_message("the first one works", _conversation_with_slots()) is None


def test_availability_refinement_ignores_non_booking_detail() -> None:
    assert _availability_refinement_from_message(
        "the furnace is making a rattling sound",
        _conversation_with_slots(),
    ) is None
