"""Check whether live Vapi assistants match what render_vapi_assistant() would send.

deploy_vapi_assistant.py's PATCH succeeding only proves Vapi accepted the
payload, not that what it stored (and will run on the next call) matches
byte-for-byte. A local prompt/tool-schema edit only reaches a phone line once
someone remembers to redeploy; this script is the "someone remembered" check,
runnable on demand instead of by hand-diffing JSON (see docs/BACKLOG.md,
"No automated check that live Vapi assistants match the rendered prompt").

By default, checks every business with a settings_json.vapi_assistant_id.
Exits non-zero if any business has drifted, so this is safe to wire into a
cron/CI job later.

Usage:
    cd api
    python scripts/check_vapi_drift.py
    python scripts/check_vapi_drift.py --business-id 22222222-2222-2222-2222-222222222222

Requires VAPI_API_KEY to be set in your .env.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import select

# Allow running from the api/ directory without installing the package.
sys.path.insert(0, ".")

from app.agents.config import AgentConfigService  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.core.database import AsyncSessionLocal  # noqa: E402
from app.models import Business  # noqa: E402


def _sorted_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Tool call order carries no meaning; sort by name so reordering isn't reported as drift."""
    return sorted(tools, key=lambda t: t.get("function", {}).get("name", ""))


def _normalize(assistant: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(assistant)
    model = dict(normalized.get("model") or {})
    if "tools" in model:
        model["tools"] = _sorted_tools(model["tools"])
    normalized["model"] = model
    return normalized


def _diff(rendered: Any, live: Any, path: str = "") -> list[str]:
    """Dotted-path mismatches, restricted to keys present in `rendered`.

    Only checks fields we actually send — Vapi's response carries server-only
    fields (id, orgId, createdAt, ...) that have no rendered counterpart and
    are expected to differ.
    """
    if isinstance(rendered, dict):
        mismatches = []
        for key, value in rendered.items():
            live_value = live.get(key) if isinstance(live, dict) else None
            mismatches.extend(_diff(value, live_value, f"{path}.{key}" if path else key))
        return mismatches
    if isinstance(rendered, list):
        if not isinstance(live, list) or len(rendered) != len(live):
            return [path]
        mismatches = []
        for i, (rendered_item, live_item) in enumerate(zip(rendered, live)):
            mismatches.extend(_diff(rendered_item, live_item, f"{path}[{i}]"))
        return mismatches
    return [] if rendered == live else [path]


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Diff live Vapi assistants against render_vapi_assistant()."
    )
    parser.add_argument(
        "--business-id",
        help="Check only this business. Defaults to all businesses with vapi_assistant_id.",
    )
    return parser.parse_args()


async def main() -> None:
    args = _parse_args()

    if not settings.vapi_api_key:
        print("ERROR: VAPI_API_KEY is not set in your .env")
        sys.exit(1)

    svc = AgentConfigService()
    clean = []
    drifted = []
    skipped = []

    async with AsyncSessionLocal() as db:
        if args.business_id:
            try:
                business_id = UUID(args.business_id)
            except ValueError:
                print(f"ERROR: Invalid business id: {args.business_id}")
                sys.exit(1)
            biz = await db.get(Business, business_id)
            if biz is None:
                print(f"ERROR: Business {business_id} not found.")
                sys.exit(1)
            businesses = [biz]
        else:
            result = await db.execute(select(Business).order_by(Business.name.asc()))
            businesses = list(result.scalars().all())

        headers = {"Authorization": f"Bearer {settings.vapi_api_key}"}
        async with httpx.AsyncClient(timeout=30) as client:
            for biz in businesses:
                assistant_id = (biz.settings_json or {}).get("vapi_assistant_id")
                if not assistant_id:
                    skipped.append((biz.name, str(biz.id)))
                    continue

                rendered = _normalize(await svc.render_vapi_assistant(str(biz.id), db))
                resp = await client.get(
                    f"https://api.vapi.ai/assistant/{assistant_id}", headers=headers
                )
                resp.raise_for_status()
                live = _normalize(resp.json())

                mismatches = _diff(rendered, live)
                if mismatches:
                    drifted.append((biz.name, str(biz.id), assistant_id, mismatches))
                    print(f"DRIFT: {biz.name} ({biz.id}) assistant={assistant_id}")
                    for path in mismatches:
                        print(f"  - {path}")
                else:
                    clean.append((biz.name, str(biz.id)))
                    print(f"OK:    {biz.name} ({biz.id}) assistant={assistant_id}")

    print(
        f"\nDone. clean={len(clean)} drifted={len(drifted)} skipped(no assistant)={len(skipped)}"
    )
    if drifted:
        print("\nRedeploy the drifted businesses with:")
        print("  make deploy-vapi")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
