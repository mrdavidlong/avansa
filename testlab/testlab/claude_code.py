"""Asking a Claude model through Claude Code (``claude -p``) on the Claude subscription.

The judges always run here, and the AI customer can too (``--customer-model claude-...``).
A call costs no API money; it counts towards the subscription's usage limits instead, and
when those run out the call fails with ClaudeCodeError, which makes the run invalid.

Every call is sealed off from this machine: no tools, no MCP servers, no settings files,
an empty temporary folder as its working folder, and no Anthropic API key in its
environment (``claude -p`` bills an API key whenever it sees one). The pattern is
api/evals/subscription_judge.py.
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
# `claude -p` bills an API key whenever it sees one, so the child never gets one.
_STRIPPED_ENV_VARS = frozenset({"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"})
_SUBSCRIPTION_AUTH_METHOD = "claude.ai"  # how `claude auth status` names a subscription
_AUTH_CHECK_TIMEOUT_S = 30
_ERROR_TEXT_CHARS = 300  # how much of a failure's text goes into the error message


class ClaudeCodeError(RuntimeError):
    """``claude -p`` gave no usable answer: a usage limit, an error, or a timeout."""


def child_env() -> dict[str, str]:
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
            env=child_env(),
            timeout=_AUTH_CHECK_TIMEOUT_S,
            check=False,
        )
        status = json.loads(result.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return False
    return bool(status.get("loggedIn")) and status.get("authMethod") == _SUBSCRIPTION_AUTH_METHOD


def parse_output(stdout: str, stderr: str, returncode: int) -> dict[str, Any]:
    """The JSON object ``claude -p --output-format json`` printed.

    Returns:
        The whole object: ``result`` holds the reply text, ``structured_output`` the
        answer when a JSON schema was given, ``duration_ms`` how long it took.

    Raises:
        ClaudeCodeError: The output isn't JSON, or it reports an error (a usage limit
            shows up this way).
    """
    try:
        output = json.loads(stdout)
    except ValueError as exc:
        raise ClaudeCodeError(
            f"claude -p exited {returncode} without JSON: {stderr[-_ERROR_TEXT_CHARS:]}"
        ) from exc
    if not isinstance(output, dict) or output.get("is_error"):
        result = output.get("result", "") if isinstance(output, dict) else output
        raise ClaudeCodeError(f"claude -p failed: {str(result)[:_ERROR_TEXT_CHARS]}")
    return output


async def ask(
    prompt: str,
    *,
    model: str,
    system_prompt: str,
    timeout_s: float,
    json_schema: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Send one prompt to ``model`` through ``claude -p`` and return its parsed output.

    Args:
        prompt: The user message, sent on stdin (it can be long).
        model: A Claude model id, e.g. "claude-opus-5-5".
        system_prompt: Replaces Claude Code's own system prompt entirely.
        timeout_s: Seconds to wait before giving up; a usage limit can make it hang.
        json_schema: When given, the answer must match it and comes back in
            ``structured_output``.

    Raises:
        ClaudeCodeError: See :func:`parse_output`; also when it takes longer than timeout_s.
    """
    # fmt: off
    arguments = [
        "-p", "--model", model,
        "--system-prompt", system_prompt,
        "--output-format", "json",
        "--tools", "", "--strict-mcp-config", "--setting-sources", "",
        "--no-session-persistence",
    ]
    # fmt: on
    if json_schema is not None:
        arguments += ["--json-schema", json.dumps(json_schema)]
    with tempfile.TemporaryDirectory(prefix="testlab-claude-") as empty_folder:
        child = await asyncio.create_subprocess_exec(
            CLAUDE_CLI,
            *arguments,
            cwd=empty_folder,  # an empty folder, so it can't read the repo
            env=child_env(),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(child.communicate(prompt.encode()), timeout_s)
        except TimeoutError as exc:
            child.kill()
            await child.wait()
            raise ClaudeCodeError(
                f"no answer after {timeout_s:.0f} s (maybe a usage limit)"
            ) from exc
    return parse_output(stdout.decode(), stderr.decode(), child.returncode or 0)
