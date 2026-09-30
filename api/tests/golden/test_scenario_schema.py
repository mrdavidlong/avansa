"""Tests for the scenario loader (evals/schema.py).

Planned cases:
- a minimal valid scenario loads; tag filtering keeps only matching scenarios;
- refused: no expected checks (e.g. an unfilled production draft), component
  without fixed_turns, id != file name, unknown key, unknown check type,
  booking check in a non-calendar mode, existing_booking outside calendar
  mode, invalid JSON, pass rate out of range;
- one bad file fails the whole directory load.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from evals.schema import DEFAULT_MIN_PASS_RATE, ScenarioLoadError, load_scenario, load_scenarios


def _valid(**overrides: Any) -> dict[str, Any]:
    scenario: dict[str, Any] = {
        "id": "sample",
        "description": "A sample scenario.",
        "tags": ["e2e"],
        "booking_mode": "calendar",
        "persona": "A homeowner.",
        "goal": "Book a repair.",
        "facts": {"name": "Pat", "phone": "425-555-0100", "service": "AC repair"},
        "expected": [{"check": "booking_created"}],
    }
    scenario.update(overrides)
    return scenario


def _write(directory: Path, data: dict[str, Any] | str, name: str = "sample") -> Path:
    path = directory / f"{name}.json"
    path.write_text(data if isinstance(data, str) else json.dumps(data))
    return path


def test_valid_scenario_loads_with_defaults(tmp_path: Path) -> None:
    scenario = load_scenario(_write(tmp_path, _valid()))

    assert scenario.id == "sample"
    assert scenario.min_pass_rate == DEFAULT_MIN_PASS_RATE
    assert scenario.expected[0].check == "booking_created"


def test_tag_filter(tmp_path: Path) -> None:
    _write(tmp_path, _valid(id="a"), name="a")
    _write(
        tmp_path,
        _valid(id="b", tags=["component"], fixed_turns=["hi"]),
        name="b",
    )

    assert [s.id for s in load_scenarios(tmp_path, tag="component")] == ["b"]
    assert [s.id for s in load_scenarios(tmp_path)] == ["a", "b"]


@pytest.mark.parametrize(
    ("data", "message"),
    [
        pytest.param(_valid(expected=[]), "expected", id="no-expected-checks"),
        pytest.param(_valid(tags=["component"]), "fixed_turns", id="component-without-turns"),
        pytest.param(_valid(id="other"), "must match the file name", id="id-mismatch"),
        pytest.param(_valid(surprise=1), "surprise", id="unknown-key"),
        pytest.param(_valid(expected=[{"check": "vibes_ok"}]), "vibes_ok", id="unknown-check"),
        pytest.param(
            _valid(booking_mode="none"),
            "can't expect a calendar booking",
            id="booking-in-none-mode",
        ),
        pytest.param(
            _valid(
                booking_mode="none",
                expected=[{"check": "no_booking"}],
                existing_booking={"service": "AC Repair"},
            ),
            "existing_booking requires",
            id="existing-booking-outside-calendar",
        ),
        pytest.param("{not json", "sample.json", id="invalid-json"),
        pytest.param(_valid(min_pass_rate=0), "min_pass_rate", id="zero-pass-rate"),
        pytest.param(_valid(min_pass_rate=1.5), "min_pass_rate", id="pass-rate-above-one"),
    ],
)
def test_invalid_scenarios_are_refused(tmp_path: Path, data: dict | str, message: str) -> None:
    with pytest.raises(ScenarioLoadError, match=message):
        load_scenario(_write(tmp_path, data))


def test_one_bad_file_fails_the_whole_load(tmp_path: Path) -> None:
    _write(tmp_path, _valid(id="good"), name="good")
    _write(tmp_path, _valid(id="bad", expected=[]), name="bad")

    with pytest.raises(ScenarioLoadError, match="bad.json"):
        load_scenarios(tmp_path)
