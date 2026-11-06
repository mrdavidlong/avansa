"""Agent configuration endpoints.

Allows owners to view and update their agent configs, and to deploy the
configured assistant to Vapi via the Vapi Management API.
"""

from __future__ import annotations

from uuid import UUID

import httpx
import structlog
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel as _BaseModel
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.config import AgentConfigService, VapiDeployResult
from app.core.auth import AuthUser, get_current_user
from app.core.database import get_db
from app.models import Agent, Business, ToolLog
from app.schemas import AgentRead, AgentUpdate
from app.services import phone_numbers

log = structlog.get_logger()
router = APIRouter()

_config_svc = AgentConfigService()


class ProvisionPhoneRequest(_BaseModel):
    """Body for POST /provision-phone."""

    # Preferred 3-digit US area code, e.g. "206". Optional: defaults to the
    # area code of the business's own phone number.
    area_code: str | None = Field(default=None, pattern=r"^\d{3}$")


@router.get("", response_model=list[AgentRead])
async def list_agents(
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[Agent]:
    """Return all agent configs for the current business."""
    result = await db.execute(
        select(Agent).where(Agent.business_id == user.business_id)
    )
    return result.scalars().all()


@router.get("/{agent_id}", response_model=AgentRead)
async def get_agent(
    agent_id: UUID,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Agent:
    """Return a single agent config."""
    agent = await db.get(Agent, agent_id)
    if agent is None or agent.business_id != user.business_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found")
    return agent


@router.patch("/{agent_id}", response_model=AgentRead)
async def update_agent(
    agent_id: UUID,
    payload: AgentUpdate,
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Agent:
    """Update an agent's instructions, tone, or voice_agent_enabled state."""
    agent = await db.get(Agent, agent_id)
    if agent is None or agent.business_id != user.business_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found")

    update_data = payload.model_dump(exclude_unset=True)
    for field, value in update_data.items():
        setattr(agent, field, value)

    await db.flush()
    await db.refresh(agent)
    log.info("agent.updated", agent_id=str(agent_id), fields=list(update_data.keys()))
    return agent


@router.post("/deploy", status_code=status.HTTP_200_OK)
async def deploy_to_vapi(
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Render and push the business's concierge agent to the Vapi Management API.

    Stores the returned vapi_assistant_id in business.settings_json so that
    subsequent deploys PATCH the existing assistant rather than creating a new one.
    Requires VAPI_API_KEY to be set in environment.
    """
    try:
        result: VapiDeployResult = await _config_svc.deploy_to_vapi(
            str(user.business_id), db
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except Exception as exc:
        log.error("deploy_to_vapi.error", error=str(exc))
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Vapi API error: {exc}",
        )

    return {
        "vapi_assistant_id": result.vapi_assistant_id,
        "deployed_at": result.deployed_at,
    }


@router.post("/provision-phone", status_code=status.HTTP_200_OK)
async def provision_phone(
    body: ProvisionPhoneRequest = ProvisionPhoneRequest(),
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Give this business an AI phone line: a Twilio number imported into Vapi.

    Buys a local number in our Twilio account (the requested area code, else
    the business phone's, else nearby), imports it into Vapi and links the
    business's assistant — see app.services.phone_numbers for why business
    numbers live in Twilio. Deploys the assistant first if needed.

    Idempotent: a provisioned business gets its existing number back, and a
    retry after a partial failure reuses the number already bought. A business
    still on a legacy free Vapi number also gets that number back — swapping
    it is a deliberate migration (scripts/provision_phones.py --replace-free-vapi).

    Errors: 400 credentials not configured; 409 no number available in or
    near the area code; 502 Twilio/Vapi refused or the assistant deploy failed.
    """
    # Row lock so a double-clicked button can't run two purchases at once.
    business = (
        await db.execute(
            select(Business).where(Business.id == user.business_id).with_for_update()
        )
    ).scalar_one_or_none()
    if business is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Business not found")

    current = business.settings_json or {}
    if phone_numbers.is_fully_provisioned(current) or phone_numbers.is_legacy_vapi_number(current):
        return {"phone_number": current[phone_numbers.NUMBER_KEY]}

    # Ensure the assistant is deployed before provisioning a number.
    vapi_assistant_id: str | None = current.get("vapi_assistant_id")
    if not vapi_assistant_id:
        try:
            result: VapiDeployResult = await _config_svc.deploy_to_vapi(
                str(user.business_id), db
            )
            vapi_assistant_id = result.vapi_assistant_id
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Could not deploy assistant before provisioning number: {exc}",
            )

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            provisioned = await phone_numbers.provision_business_phone(
                business,
                assistant_id=vapi_assistant_id,
                area_code=body.area_code,
                client=client,
            )
    except phone_numbers.PhoneNumbersNotConfiguredError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except phone_numbers.NoNumberAvailableError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except phone_numbers.ProviderRefusedError as exc:
        log.error(
            "provision_phone.provider_error",
            provider=exc.provider,
            status=exc.status_code,
            body=exc.body,
        )
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    if provisioned.bought:
        # Audit trail: a purchased number is billed every month until released.
        db.add(
            ToolLog(
                business_id=business.id,
                tool_name="phone_number_provision",
                input_json={"actor_user_id": str(user.id), "area_code": body.area_code},
                output_json={
                    "phone_number": provisioned.phone_number,
                    "twilio_phone_number_sid": business.settings_json[phone_numbers.TWILIO_SID_KEY],
                },
            )
        )
    await db.flush()

    log.info(
        "provision_phone.success",
        business_id=str(user.business_id),
        phone=provisioned.phone_number,
        bought=provisioned.bought,
    )
    return {"phone_number": provisioned.phone_number}


@router.get("/preview/system-prompt")
async def preview_system_prompt(
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Return the rendered system prompt for inspection (no external API calls)."""
    prompt = await _config_svc.render_system_prompt(str(user.business_id), db)
    return {"system_prompt": prompt}


@router.get("/preview/vapi-assistant")
async def preview_vapi_assistant(
    user: AuthUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Return the Vapi assistant JSON for inspection (no external API calls)."""
    assistant = await _config_svc.render_vapi_assistant(str(user.business_id), db)
    return assistant
