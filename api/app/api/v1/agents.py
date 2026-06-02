"""Agent configuration endpoints.

Allows owners to view and update their agent configs, and to deploy the
configured assistant to Vapi via the Vapi Management API.
"""

from __future__ import annotations

import json
import re
from uuid import UUID

import httpx
import structlog
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel as _BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.config import AgentConfigService, VapiDeployResult
from app.core.auth import AuthUser, get_current_user
from app.core.config import settings
from app.core.database import get_db
from app.models import Agent, Business
from app.schemas import AgentRead, AgentUpdate

log = structlog.get_logger()
router = APIRouter()

_config_svc = AgentConfigService()


class ProvisionPhoneRequest(_BaseModel):
    area_code: str | None = None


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
    """Provision a VAPI phone number for this business and link it to the assistant.

    Idempotent — returns the existing number if one is already provisioned.
    Deploys the assistant first if it has not been deployed yet.
    Requires VAPI_API_KEY to be set in environment.
    """
    business = await db.get(Business, user.business_id)
    if business is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Business not found")

    # Idempotent: return existing number if already provisioned.
    # "Provisioned" requires BOTH the number AND the Vapi id — a display
    # string without an id is a stale placeholder (legacy seed value) and
    # should not block a real provisioning attempt. Vapi returns both
    # together, so missing id ⇒ never created through us.
    existing_number = business.settings_json.get("vapi_phone_number")
    existing_id = business.settings_json.get("vapi_phone_number_id")
    if existing_number and existing_id:
        return {"phone_number": existing_number}

    if not settings.vapi_api_key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="VAPI_API_KEY is not configured",
        )

    # Ensure the assistant is deployed before provisioning a number.
    vapi_assistant_id: str | None = business.settings_json.get("vapi_assistant_id")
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

    headers = {
        "Authorization": f"Bearer {settings.vapi_api_key}",
        "Content-Type": "application/json",
    }
    payload: dict = {
        "provider": "vapi",
        "name": f"{business.name} AI Line",
        "assistantId": vapi_assistant_id,
    }
    if body.area_code:
        payload["numberDesiredAreaCode"] = body.area_code.strip().lstrip("+1").strip()
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(
            "https://api.vapi.ai/phone-number",
            headers=headers,
            content=json.dumps(payload),
        )
        if not resp.is_success:
            log.error("provision_phone.vapi_error", status=resp.status_code, body=resp.text)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Vapi error: {resp.text}",
            )
        data = resp.json()

    # VAPI returns the number in the "number" field; normalize to E.164.
    raw: str = data.get("number") or data.get("phoneNumber") or ""
    digits = re.sub(r"\D", "", raw)
    phone_number = f"+{digits}" if not raw.startswith("+") else f"+{digits}"
    phone_number_id: str = data.get("id", "")

    business.settings_json = {
        **business.settings_json,
        "vapi_phone_number": phone_number,
        "vapi_phone_number_id": phone_number_id,
    }
    await db.flush()

    log.info("provision_phone.success", business_id=str(user.business_id), phone=phone_number)
    return {"phone_number": phone_number}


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
