"""Give businesses an AI phone line: a Twilio number imported into Vapi.

Runs the same code as ``POST /api/v1/agents/provision-phone``
(``app.services.phone_numbers``) across every business in the DB, or one.
Why business numbers live in Twilio: docs/ARCHITECTURE.md §9.

For each business without a Twilio-backed line this script:

  1. Deploys the assistant first if no ``vapi_assistant_id`` is recorded.
  2. Buys a local Twilio number (``--area-code``, else the business phone's
     area code, else within 50 miles of the business phone) — or reuses one
     already bought for it, so re-running never buys twice.
  3. Imports it into Vapi linked to the assistant, and saves
     ``vapi_phone_number`` / ``vapi_phone_number_id`` / ``twilio_phone_number_sid``.

Businesses still on a legacy free Vapi number are skipped unless
``--replace-free-vapi`` is passed: then each gets a Twilio number first and its
free Vapi number is deleted last, so the line never goes dead. The phone number
changes — update anything that shows the old one (demo pages, docs).

Usage:
    cd api
    python scripts/provision_phones.py
    python scripts/provision_phones.py --business-id 22222222-2222-2222-2222-222222222226
    python scripts/provision_phones.py --area-code 425
    python scripts/provision_phones.py --replace-free-vapi
    python scripts/provision_phones.py --dry-run

Requires VAPI_API_KEY, WEBHOOK_URL, TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from uuid import UUID

import httpx
from sqlalchemy import select

# Allow running from the api/ directory without installing the package.
sys.path.insert(0, ".")

from app.agents.config import AgentConfigService  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.core.database import AsyncSessionLocal  # noqa: E402
from app.models import Business  # noqa: E402
from app.services import phone_numbers  # noqa: E402


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Give businesses a Twilio-backed AI phone line, imported into Vapi."
    )
    parser.add_argument(
        "--business-id",
        help="Provision for only this business. Defaults to every business missing a line.",
    )
    parser.add_argument(
        "--area-code",
        help=(
            "Preferred 3-digit US area code (e.g. 425). Defaults to each business's "
            "own phone area code; nearby numbers are used if it has none left."
        ),
    )
    parser.add_argument(
        "--replace-free-vapi",
        action="store_true",
        help=(
            "Also move businesses off legacy free Vapi numbers: buy a Twilio number, "
            "then delete the free one. Their phone number changes."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List what would be provisioned without calling Twilio/Vapi or writing to the DB.",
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
    if not args.dry_run and not (settings.twilio_account_sid and settings.twilio_auth_token):
        print("ERROR: TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN are not set in your .env")
        sys.exit(1)

    svc = AgentConfigService()
    provisioned: list[tuple[str, str, str]] = []  # (business name, business id, E.164)
    skipped: list[tuple[str, str, str]] = []  # (business name, business id, reason)
    failed: list[tuple[str, str, str]] = []  # (business name, business id, error)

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

        if not businesses:
            print("No businesses in the DB.")
            return

        async with httpx.AsyncClient(timeout=30) as client:
            for biz in businesses:
                # Snapshot name/id as plain strings up front. After a commit
                # or rollback the session expires ORM attributes, and reading
                # biz.name here would trigger a sync lazy-load on an async
                # engine (MissingGreenlet). Capturing once before the try
                # block keeps the log/error paths cheap and crash-free.
                biz_name = biz.name
                biz_id = str(biz.id)
                business_settings = biz.settings_json or {}
                existing_number = business_settings.get(phone_numbers.NUMBER_KEY)

                if phone_numbers.is_fully_provisioned(business_settings):
                    skipped.append((biz_name, biz_id, f"already has {existing_number}"))
                    print(f"Skipped: {biz_name} ({biz_id}) already has {existing_number}")
                    continue
                legacy = phone_numbers.is_legacy_vapi_number(business_settings)
                if legacy and not args.replace_free_vapi:
                    skipped.append((biz_name, biz_id, f"free Vapi number {existing_number}"))
                    print(
                        f"Skipped: {biz_name} ({biz_id}) is on free Vapi number "
                        f"{existing_number} (pass --replace-free-vapi to move it to Twilio)"
                    )
                    continue

                if args.dry_run:
                    skipped.append((biz_name, biz_id, "dry-run"))
                    action = (
                        f"replace free Vapi number {existing_number}" if legacy else "provision"
                    )
                    print(f"Would {action}: {biz_name} ({biz_id})")
                    continue

                try:
                    async with db.begin_nested():
                        assistant_id = business_settings.get("vapi_assistant_id")
                        if not assistant_id:
                            deployed = await svc.deploy_to_vapi(biz_id, db)
                            assistant_id = deployed.vapi_assistant_id
                        outcome = await phone_numbers.provision_business_phone(
                            biz,
                            assistant_id=assistant_id,
                            area_code=args.area_code,
                            client=client,
                            replace_legacy=args.replace_free_vapi,
                        )
                        await db.flush()
                    await db.commit()
                except Exception as exc:  # noqa: BLE001 - script should report every failure.
                    await db.rollback()
                    failed.append((biz_name, biz_id, str(exc)))
                    print(f"FAILED: {biz_name} ({biz_id}): {exc}")
                    continue

                provisioned.append((biz_name, biz_id, outcome.phone_number))
                replaced = f" (replaced {existing_number})" if legacy else ""
                print(f"Provisioned: {biz_name} ({biz_id}) → {outcome.phone_number}{replaced}")

    print(f"Done. provisioned={len(provisioned)} skipped={len(skipped)} failed={len(failed)}")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
