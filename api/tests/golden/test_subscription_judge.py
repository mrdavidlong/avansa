"""Grading on the Claude Code subscription. A tiny fake ``claude`` program stands in for the
real one, so nothing is sent anywhere.

Planned cases: signed in with a subscription, with a billed Console account, signed out, no
CLI, unreadable status; a good grade; the API key never reaching the child; a usage limit,
a crash and a missing answer; which judge each --judge choice picks.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from evals import judge, run_langsmith, subscription_judge
from evals.subscription_judge import SubscriptionJudgeError

GOOD_GRADE = {name: {"score": 4, "justification": "Fine."} for name in judge.CRITERIA}


def _install_fake_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, output: str, exit_code: int = 0
) -> Path:
    """Put a ``claude`` on PATH that prints ``output``; returns the file it records its
    environment, arguments and input in."""
    record, answer = tmp_path / "record.txt", tmp_path / "answer.txt"
    answer.write_text(output)
    cli = tmp_path / "claude"
    cli.write_text(
        f'#!/bin/sh\n{{ env; echo "$@"; cat; }} > "{record}"\ncat "{answer}"\nexit {exit_code}\n'
    )
    cli.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}/usr/bin{os.pathsep}/bin")
    return record


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        pytest.param('{"loggedIn": true, "authMethod": "claude.ai"}', True, id="subscription"),
        pytest.param('{"loggedIn": true, "authMethod": "console"}', False, id="billed-console"),
        pytest.param('{"loggedIn": false, "authMethod": "claude.ai"}', False, id="signed-out"),
        pytest.param("not json", False, id="unreadable"),
    ],
)
def test_is_signed_in(
    status: str, expected: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a Claude subscription sign-in counts as free."""
    _install_fake_cli(tmp_path, monkeypatch, status)
    assert subscription_judge.is_signed_in() is expected


def test_not_signed_in_without_the_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A machine without Claude Code, such as CI, isn't signed in."""
    monkeypatch.setenv("PATH", str(tmp_path))
    assert subscription_judge.is_signed_in() is False


async def _grade() -> judge.JudgeVerdict:
    """Grade one short chat on the subscription."""
    return await judge.judge_conversation(
        booking_mode="none",
        transcript="CUSTOMER: Hi",
        business_config="Mike's HVAC",
        tool_calls=[],
        scenario_goal="Say hi",
        on_subscription=True,
    )


async def test_grades_without_the_api_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A grade comes back in the judge's own format. The child gets the chat and the judge's
    model but never the API key, which would make it bill."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secret")
    record = _install_fake_cli(tmp_path, monkeypatch, json.dumps({"structured_output": GOOD_GRADE}))

    verdict = await _grade()

    assert verdict.passed()
    sent = record.read_text()
    assert "CUSTOMER: Hi" in sent
    assert f"--model {judge.JUDGE_MODEL}" in sent
    assert "sk-ant-secret" not in sent


@pytest.mark.parametrize(
    ("output", "exit_code", "message"),
    [
        pytest.param(
            '{"is_error": true, "result": "You\'ve hit your session limit"}',
            1,
            "session limit",
            id="usage-limit",
        ),
        pytest.param("", 1, "exited 1 without JSON", id="crash"),
        pytest.param('{"result": "Looks good!"}', 0, "Looks good!", id="no-structured-answer"),
    ],
)
async def test_failed_grade_is_an_error(
    output: str, exit_code: int, message: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Anything but a proper grade is an error that says why, never a pass."""
    _install_fake_cli(tmp_path, monkeypatch, output, exit_code)
    with pytest.raises(SubscriptionJudgeError, match=message):
        await _grade()


@pytest.mark.parametrize(
    ("requested", "signed_in", "expected"),
    [
        pytest.param("auto", True, "subscription", id="auto-signed-in"),
        pytest.param("auto", False, "api", id="auto-signed-out"),
        pytest.param("api", True, "api", id="api-by-name"),
        pytest.param("subscription", True, "subscription", id="subscription-by-name"),
    ],
)
def test_choose_judge(
    requested: str, signed_in: bool, expected: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Grading is free whenever it can be, unless the API is asked for."""
    monkeypatch.setattr(subscription_judge, "is_signed_in", lambda: signed_in)
    assert run_langsmith._choose_judge(requested) == expected


def test_asking_for_a_missing_subscription_stops_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """Asked for by name but signed out: it stops instead of billing the API."""
    monkeypatch.setattr(subscription_judge, "is_signed_in", lambda: False)
    with pytest.raises(SystemExit, match="claude auth login"):
        run_langsmith._choose_judge("subscription")
