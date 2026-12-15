"""Where the lab finds the repo and the two model keys it needs."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path


def _git(*args: str, cwd: Path) -> str:
    """Run git and return its trimmed output.

    Raises:
        RuntimeError: git failed; its error output is included.
    """
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def repo_root() -> Path:
    """The checkout the lab is running from (a worktree counts)."""
    return Path(_git("rev-parse", "--show-toplevel", cwd=Path(__file__).parent))


def main_checkout() -> Path:
    """The repo's main checkout, where api/.env lives, even when the lab runs from a
    worktree."""
    common = _git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=repo_root())
    return Path(common).parent


def env_file_values() -> dict[str, str]:
    """``KEY=value`` lines of the main checkout's api/.env, with comments and quotes removed.

    The lab only ever reads the two model keys from it.
    """
    path = main_checkout() / "api" / ".env"
    if not path.exists():
        return {}
    values = {}
    for line in path.read_text().splitlines():
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.split(" #", 1)[0].strip().strip('"').strip("'")
    return values


def secret(name: str) -> str:
    """A key from this environment, else from api/.env; "" when neither has it."""
    return os.environ.get(name) or env_file_values().get(name, "")
