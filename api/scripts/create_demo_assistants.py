"""Create the three landing-page demo assistants in Vapi.

Reads `vapi/{hvac-mikes,medspa-glow,law-smith-partners}.json` and POSTs each
to the Vapi Management API using the current VAPI_API_KEY. Prints the
resulting assistant IDs in env-var format ready to paste into Vercel
(landing) and Railway/`.env` (any place that needs them).

Usage:
    cd api
    VAPI_API_KEY=<key for target Vapi workspace> \\
      uv run python scripts/create_demo_assistants.py

By default the script lists existing assistants in the workspace and skips
any whose `name` field matches a config it would otherwise create. That
makes re-runs safe (no accidental duplicates) and makes partial recovery
straightforward — if one POST fails mid-batch, fix the cause and re-run;
already-created ones are kept.

Pass --force to bypass the dedupe and POST every config unconditionally.
Use only when you intentionally want a duplicate (e.g. comparing a tweaked
config side-by-side).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import httpx

# (config filename, env-var label printed at the end)
DEMOS: list[tuple[str, str]] = [
    ("hvac-mikes.json", "NEXT_PUBLIC_VAPI_ASSISTANT_HVAC"),
    ("medspa-glow.json", "NEXT_PUBLIC_VAPI_ASSISTANT_MEDSPA"),
    ("law-smith-partners.json", "NEXT_PUBLIC_VAPI_ASSISTANT_LAW"),
]

VAPI_BASE = "https://api.vapi.ai"
# scripts/create_demo_assistants.py → api → repo root → vapi/
REPO_ROOT = Path(__file__).resolve().parents[2]
VAPI_DIR = REPO_ROOT / "vapi"


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else "")
    p.add_argument(
        "--force",
        action="store_true",
        help="Create even if an assistant with the same name already exists.",
    )
    return p.parse_args()


def main() -> None:
    args = _parse_args()

    api_key = os.environ.get("VAPI_API_KEY")
    if not api_key:
        print("ERROR: VAPI_API_KEY not set in environment.")
        sys.exit(1)

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    results: list[tuple[str, str, str]] = []  # (env_var, assistant_id, action)

    with httpx.Client(timeout=30) as client:
        # Pre-fetch existing assistants for dedupe. We compare by `name`
        # because that's how each config self-identifies (the JSONs declare
        # "Avansa Demo — Mike's HVAC" etc.).
        existing_by_name: dict[str, str] = {}
        if not args.force:
            resp = client.get(f"{VAPI_BASE}/assistant", headers=headers)
            try:
                resp.raise_for_status()
            except httpx.HTTPStatusError as exc:
                print(f"FAILED to list existing assistants: {exc}")
                print(f"Response: {resp.text[:500]}")
                sys.exit(1)
            existing_by_name = {
                a.get("name"): a.get("id")
                for a in (resp.json() or [])
                if a.get("name")
            }

        # Per-assistant failures don't abort the batch — they're collected and
        # reported at the end. Fixing one config and re-running picks up where
        # the previous run left off (the dedupe-by-name keeps any that did
        # succeed).
        failures: list[tuple[str, str]] = []  # (name, error message)

        for filename, env_var in DEMOS:
            path = VAPI_DIR / filename
            if not path.exists():
                failures.append((filename, f"file not found at {path}"))
                print(f"✗ missing file:  {path}")
                continue

            try:
                config = json.loads(path.read_text())
            except json.JSONDecodeError as exc:
                failures.append((filename, f"invalid JSON: {exc}"))
                print(f"✗ invalid JSON:  {path}: {exc}")
                continue

            name = config.get("name", "")
            if not name:
                failures.append((filename, "config has no `name` field"))
                print(f"✗ no name field: {path}")
                continue

            if not args.force and name in existing_by_name:
                results.append((env_var, existing_by_name[name], "kept-existing"))
                print(f"= kept existing: {name}  →  {existing_by_name[name]}")
                continue

            resp = client.post(f"{VAPI_BASE}/assistant", headers=headers, json=config)
            try:
                resp.raise_for_status()
            except httpx.HTTPStatusError as exc:
                # Trim to keep the per-line failure scannable — full body still
                # printed in the summary at the end.
                short = resp.text[:200].replace("\n", " ")
                failures.append((name, f"{exc} :: {resp.text[:1000]}"))
                print(f"✗ create failed: {name}: {short}…")
                continue

            assistant_id = resp.json().get("id", "")
            results.append((env_var, assistant_id, "created"))
            print(f"+ created:       {name}  →  {assistant_id}")

    print()
    if results:
        print("Paste these into Vercel (landing) → Environment Variables:")
        print("-" * 64)
        for env_var, aid, _ in results:
            print(f"{env_var}={aid}")
        print("-" * 64)
        print("Public key (NEXT_PUBLIC_VAPI_PUBLIC_KEY) is workspace-scoped — copy it")
        print("from Vapi → API Keys → Public Keys. It's not in this script's output.")

    if failures:
        print()
        print(f"FAILED: {len(failures)} / {len(DEMOS)} assistant(s) did not create. Details:")
        print("-" * 64)
        for name, err in failures:
            print(f"• {name}")
            print(f"  {err}")
        print("-" * 64)
        print("Fix the cause and re-run — dedupe will skip anything already created.")
        sys.exit(1)


if __name__ == "__main__":
    main()
