"""Deploy DB-rendered Vapi assistants.

By default, this updates every business that already has a
settings_json.vapi_assistant_id. Use --business-id to update just one business.

Usage:
    cd api
    python scripts/deploy_vapi_assistant.py
    python scripts/deploy_vapi_assistant.py --business-id 22222222-2222-2222-2222-222222222222

Requires VAPI_API_KEY and WEBHOOK_URL to be set in your .env.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from uuid import UUID

from sqlalchemy import select

# Allow running from the api/ directory without installing the package.
sys.path.insert(0, ".")

from app.agents.config import AgentConfigService  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.core.database import AsyncSessionLocal  # noqa: E402
from app.models import Business  # noqa: E402


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Deploy rendered assistants to Vapi.")
    parser.add_argument(
        "--business-id",
        help="Deploy only this business. Defaults to all businesses with vapi_assistant_id.",
    )
    parser.add_argument(
        "--include-uncreated",
        action="store_true",
        help=(
            "Also deploy businesses that don't yet have a vapi_assistant_id "
            "(POST creates a new assistant and persists the ID). Use when "
            "bootstrapping a fresh Vapi workspace."
        ),
    )
    return parser.parse_args()


async def main() -> None:
    args = _parse_args()

    if not settings.vapi_api_key:
        print("ERROR: VAPI_API_KEY is not set in your .env")
        sys.exit(1)
    if not settings.webhook_url:
        print("ERROR: WEBHOOK_URL is not set in your .env (e.g. https://abc.ngrok.io)")
        sys.exit(1)

    svc = AgentConfigService()
    deployed = []
    skipped = []
    failed = []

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
            all_businesses = list(result.scalars().all())
            if args.include_uncreated:
                businesses = all_businesses
            else:
                businesses = [
                    biz
                    for biz in all_businesses
                    if (biz.settings_json or {}).get("vapi_assistant_id")
                ]

        if not businesses:
            print("No businesses with settings_json.vapi_assistant_id found.")
            return

        for biz in businesses:
            assistant_id = (biz.settings_json or {}).get("vapi_assistant_id")
            # In --include-uncreated mode, deploy_to_vapi will POST and persist
            # a new ID. Outside that mode we skip — preserves the historical
            # default of "only touch businesses we've deployed before".
            if not assistant_id and not args.include_uncreated:
                skipped.append((biz.name, str(biz.id), "missing vapi_assistant_id"))
                continue

            try:
                async with db.begin_nested():
                    deploy_result = await svc.deploy_to_vapi(str(biz.id), db)
                await db.commit()
            except Exception as exc:  # noqa: BLE001 - script should report all failures.
                await db.rollback()
                failed.append((biz.name, str(biz.id), assistant_id, str(exc)))
                print(f"FAILED: {biz.name} ({biz.id}) assistant={assistant_id}: {exc}")
                continue

            deployed.append((biz.name, str(biz.id), deploy_result.vapi_assistant_id))
            print(f"Deployed: {biz.name} ({biz.id}) assistant={deploy_result.vapi_assistant_id}")

    print(f"Webhook URL:        {settings.webhook_url}/api/v1/vapi/webhook")
    print(f"Done. deployed={len(deployed)} skipped={len(skipped)} failed={len(failed)}")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
