"""Deploy the DB-rendered Vapi assistant for Mike's HVAC.

Run once after initial setup to register the existing Vapi assistant ID, then
re-run any time you want to push config changes (system prompt, tools, voice).

Usage:
    cd api
    python scripts/deploy_vapi_assistant.py

Requires VAPI_API_KEY and VAPI_WEBHOOK_URL to be set in your .env.
"""

from __future__ import annotations

import asyncio
import sys
from uuid import UUID

# Allow running from the api/ directory without installing the package.
sys.path.insert(0, ".")

from app.agents.config import AgentConfigService  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.core.database import AsyncSessionLocal  # noqa: E402
from app.models import Business  # noqa: E402

BUSINESS_ID = "22222222-2222-2222-2222-222222222222"
# The Vapi assistant already created for Mike's HVAC.
EXISTING_VAPI_ASSISTANT_ID = "fc80b135-76d8-4ac1-930a-aee2a38f1ac1"


async def main() -> None:
    if not settings.vapi_api_key:
        print("ERROR: VAPI_API_KEY is not set in your .env")
        sys.exit(1)
    if not settings.vapi_webhook_url:
        print("ERROR: VAPI_WEBHOOK_URL is not set in your .env (e.g. https://abc.ngrok.io)")
        sys.exit(1)

    async with AsyncSessionLocal() as db:
        # Step 1: store the existing Vapi assistant ID so deploy_to_vapi PATCHes it.
        async with db.begin():
            biz = await db.get(Business, UUID(BUSINESS_ID))
            if biz is None:
                print(f"ERROR: Business {BUSINESS_ID} not found. Run `make seed` first.")
                sys.exit(1)
            current_id = biz.settings_json.get("vapi_assistant_id")
            if current_id != EXISTING_VAPI_ASSISTANT_ID:
                biz.settings_json = {
                    **biz.settings_json,
                    "vapi_assistant_id": EXISTING_VAPI_ASSISTANT_ID,
                }
                print(f"Registered assistant ID: {EXISTING_VAPI_ASSISTANT_ID}")

        # Step 2: render and push to Vapi (PATCH since ID is now set).
        async with db.begin():
            svc = AgentConfigService()
            result = await svc.deploy_to_vapi(BUSINESS_ID, db)

    print(f"Deployed assistant: {result.vapi_assistant_id}")
    print(f"Webhook URL:        {settings.vapi_webhook_url}/api/v1/vapi/webhook")
    print("Done. Call (206) 828 9680 to test.")


if __name__ == "__main__":
    asyncio.run(main())
