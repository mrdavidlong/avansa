"""Where the lab finds the repo, the two model keys it needs, and where it saves results."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

RESULTS_DIR_ENV = "TESTLAB_RESULTS_DIR"
# Outside the repo on purpose: rounds are often run from a git worktree, and a results
# folder inside it was deleted with the worktree. One folder also keeps every round,
# from every checkout, in one place.
DEFAULT_RESULTS_DIR = Path.home() / ".avansa" / "testlab-results"


def results_dir() -> Path:
    """The folder each round's results go in, one subfolder per round.

    ``TESTLAB_RESULTS_DIR`` overrides the default (``~`` is expanded); otherwise
    ``~/.avansa/testlab-results``. The folder is created when the first round saves.
    """
    configured = os.environ.get(RESULTS_DIR_ENV)
    return Path(configured).expanduser() if configured else DEFAULT_RESULTS_DIR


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
