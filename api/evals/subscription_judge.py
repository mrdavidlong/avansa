"""Grade eval chats on a Claude Code subscription, so the judge costs nothing per run.

The judge was 92% of what an end-to-end eval of a Claude Haiku agent cost (2026-12-13).
Each grade is one ``claude -p`` child process with no tools, settings or saved session,
run in an empty folder so it can't read this repo. The prompt, model and answer format are
the API judge's own; only who pays changes. One difference: the CLI can't set temperature 0.

Borrowed from avansa-assistant's ``api/sim/subscription_grader.py``.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import tempfile
from typing import Any

CLAUDE_CLI = "claude"
# `claude -p` bills an API key whenever it sees one, so the child never gets it.
_STRIPPED_ENV_VARS = frozenset({"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"})
# How `claude auth status` names a subscription sign-in; a Console sign-in would bill.
_SUBSCRIPTION_AUTH_METHOD = "claude.ai"
_AUTH_CHECK_TIMEOUT_S = 30
# A grade takes under a minute; longer means the CLI is waiting out a usage limit.
_GRADE_TIMEOUT_S = 300


class SubscriptionJudgeError(RuntimeError):
    """The subscription couldn't grade: a usage limit, an error, or an unreadable answer."""


def _child_env() -> dict[str, str]:
    """This process's environment without the Anthropic API keys."""
    return {name: value for name, value in os.environ.items() if name not in _STRIPPED_ENV_VARS}


def is_signed_in() -> bool:
    """Whether the ``claude`` CLI is installed and signed in to a Claude subscription."""
    if shutil.which(CLAUDE_CLI) is None:
        return False
    try:
        result = subprocess.run(
            [CLAUDE_CLI, "auth", "status"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=_child_env(),
            timeout=_AUTH_CHECK_TIMEOUT_S,
            check=False,
        )
        status = json.loads(result.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return False
    return bool(status.get("loggedIn")) and status.get("authMethod") == _SUBSCRIPTION_AUTH_METHOD


def parse_answer(stdout: str, stderr: str, returncode: int) -> dict[str, Any]:
    """The structured answer in one child's output.

    Args:
        stdout: Its standard output (``--output-format json``).
        stderr: Its standard error, quoted when stdout can't be read.
        returncode: Its exit status.

    Raises:
        SubscriptionJudgeError: It failed, hit a usage limit, or gave no answer in the schema.
    """
    try:
        answer = json.loads(stdout)
    except ValueError as exc:
        raise SubscriptionJudgeError(
            f"claude -p exited {returncode} without JSON: {stderr.strip()[-300:]}"
        ) from exc
    structured = answer.get("structured_output")
    if answer.get("is_error") or not isinstance(structured, dict):
        raise SubscriptionJudgeError(f"claude -p failed: {str(answer.get('result', ''))[:300]}")
    return structured


async def ask(*, model: str, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
    """Ask Claude one question on the subscription.

    Args:
        model: Full model id.
        system: The whole system prompt.
        prompt: The user message.
        schema: JSON Schema the answer must follow.

    Returns:
        The answer, as ``schema`` describes it.

    Raises:
        SubscriptionJudgeError: See :func:`parse_answer`; also when it takes too long.
    """
    # fmt: off
    arguments = [
        "-p", "--model", model,
        "--system-prompt", system,
        "--output-format", "json", "--json-schema", json.dumps(schema),
        "--tools", "", "--strict-mcp-config", "--setting-sources", "",
        "--no-session-persistence",
    ]
    # fmt: on
    with tempfile.TemporaryDirectory(prefix="eval-judge-") as empty_folder:
        child = await asyncio.create_subprocess_exec(
            CLAUDE_CLI,
            *arguments,
            cwd=empty_folder,
            env=_child_env(),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                child.communicate(prompt.encode()), _GRADE_TIMEOUT_S
            )
        except TimeoutError as exc:
            child.kill()
            await child.wait()
            raise SubscriptionJudgeError(
                f"no grade after {_GRADE_TIMEOUT_S} seconds (maybe a usage limit)"
            ) from exc
    return parse_answer(stdout.decode(), stderr.decode(), child.returncode or 0)
