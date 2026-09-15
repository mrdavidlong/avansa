"""Provision Vapi phone numbers for businesses that don't have one yet.

Mirrors the runtime ``POST /api/v1/agents/provision-phone`` endpoint, but
runs across every business in the DB so a fresh Vapi workspace can be
bootstrapped in one command.

For each business missing ``settings_json.vapi_phone_number`` this script:

  1. Deploys the assistant first if no ``vapi_assistant_id`` is recorded
     (reuses ``AgentConfigService.deploy_to_vapi`` for parity with the API).
  2. POSTs to ``https://api.vapi.ai/phone-number`` with ``assistantId`` so
     Vapi creates the number AND binds it to that assistant in one shot.
  3. Persists ``vapi_phone_number`` (E.164) and ``vapi_phone_number_id``
     back into ``business.settings_json``.

Usage:
    cd api
    python scripts/provision_phones.py
    python scripts/provision_phones.py --business-id 22222222-2222-2222-2222-222222222226
    python scripts/provision_phones.py --area-code 425
    python scripts/provision_phones.py --dry-run

Requires VAPI_API_KEY and WEBHOOK_URL in your .env.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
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


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Provision Vapi phone numbers for businesses that lack one."
    )
    parser.add_argument(
        "--business-id",
        help="Provision for only this business. Defaults to every business missing a number.",
    )
    parser.add_argument(
        "--area-code",
        help=(
            "Desired US area code (e.g. 425). Vapi inventory is sparse and the "
            "request will 400 with hints if the code is unavailable — omit to let "
            "Vapi pick."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List what would be provisioned without calling Vapi or writing to the DB.",
    )
    return parser.parse_args()


async def _provision_one(
    business: Business,
    *,
    svc: AgentConfigService,
    client: httpx.AsyncClient,
    headers: dict[str, str],
    area_code: str | None,
    db,
) -> tuple[str, str]:
    """Provision a number for one business. Returns (phone_number, phone_number_id).

    Mirrors ``api/app/api/v1/agents.py::provision_phone`` so the script and the
    runtime endpoint stay behaviourally identical.
    """
    # 1) Ensure the assistant exists in Vapi — same prerequisite as the endpoint.
    assistant_id: str | None = (business.settings_json or {}).get("vapi_assistant_id")
    if not assistant_id:
        deploy_result = await svc.deploy_to_vapi(str(business.id), db)
        assistant_id = deploy_result.vapi_assistant_id

    # 2) Create + attach the number in a single Vapi call.
    payload: dict = {
        "provider": "vapi",
        "name": f"{business.name} AI Line",
        "assistantId": assistant_id,
    }
    if area_code:
        # Vapi expects the bare 3-digit code; strip a leading +1 if the user
        # passed an E.164-prefixed value.
        payload["numberDesiredAreaCode"] = area_code.strip().lstrip("+1").strip()

    resp = await client.post(
        "https://api.vapi.ai/phone-number",
        headers=headers,
        content=json.dumps(payload),
    )
    if not resp.is_success:
        raise RuntimeError(f"Vapi {resp.status_code}: {resp.text}")
    data = resp.json()

    raw: str = data.get("number") or data.get("phoneNumber") or ""
    digits = re.sub(r"\D", "", raw)
    phone_number = raw if raw.startswith("+") else f"+{digits}"
    phone_number_id: str = data.get("id", "")

    # 3) Persist — same shape as the API endpoint so the UI picks it up.
    business.settings_json = {
        **business.settings_json,
        "vapi_phone_number": phone_number,
        "vapi_phone_number_id": phone_number_id,
    }
    await db.flush()
    return phone_number, phone_number_id


async def main() -> None:
    args = _parse_args()

    if not settings.vapi_api_key:
        print("ERROR: VAPI_API_KEY is not set in your .env")
        sys.exit(1)
    if not settings.webhook_url:
        print("ERROR: WEBHOOK_URL is not set in your .env (e.g. https://abc.ngrok.io)")
        sys.exit(1)

    svc = AgentConfigService()
    provisioned: list[tuple[str, str, str]] = []
    skipped: list[tuple[str, str, str]] = []
    failed: list[tuple[str, str, str]] = []

    headers = {
        "Authorization": f"Bearer {settings.vapi_api_key}",
        "Content-Type": "application/json",
    }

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

                # "Provisioned" means BOTH the number AND the Vapi id are
                # present. A display string without an id is a stale
                # placeholder (e.g. legacy seed values) and should not block
                # a real provisioning run — Vapi returns both together, so a
                # missing id means the number was never created through us.
                business_settings = biz.settings_json or {}
                existing_number = business_settings.get("vapi_phone_number")
                existing_id = business_settings.get("vapi_phone_number_id")
                if existing_number and existing_id:
                    skipped.append((biz_name, biz_id, f"already has {existing_number}"))
                    print(f"Skipped: {biz_name} ({biz_id}) already has {existing_number}")
                    continue
                if existing_number and not existing_id:
                    print(
                        f"Note: {biz_name} ({biz_id}) has a stale "
                        f"vapi_phone_number ({existing_number}) with no id — "
                        "treating as unprovisioned."
                    )

                if args.dry_run:
                    skipped.append((biz_name, biz_id, "dry-run"))
                    print(f"Would provision: {biz_name} ({biz_id})")
                    continue

                try:
                    async with db.begin_nested():
                        number, number_id = await _provision_one(
                            biz,
                            svc=svc,
                            client=client,
                            headers=headers,
                            area_code=args.area_code,
                            db=db,
                        )
                    await db.commit()
                except Exception as exc:  # noqa: BLE001 - script should report every failure.
                    await db.rollback()
                    failed.append((biz_name, biz_id, str(exc)))
                    print(f"FAILED: {biz_name} ({biz_id}): {exc}")
                    continue

                provisioned.append((biz_name, biz_id, number))
                print(f"Provisioned: {biz_name} ({biz_id}) → {number} (id={number_id})")

    print(
        f"Done. provisioned={len(provisioned)} skipped={len(skipped)} failed={len(failed)}"
    )
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
