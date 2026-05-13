"""Utility to write an audit record for every agent tool call."""

from __future__ import annotations

import json
from typing import Any

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ToolLog

log = structlog.get_logger()


async def write_tool_log(
    *,
    db: AsyncSession,
    business_id: str,
    tool_name: str,
    input_data: dict[str, Any],
    output_data: Any = None,
    error: str | None = None,
) -> None:
    """Persist one ToolLog row. Called by every tool function."""
    # Coerce output to something JSON-serialisable.
    if output_data is None:
        output_json = None
    elif isinstance(output_data, dict):
        output_json = output_data
    else:
        try:
            output_json = {"result": json.loads(json.dumps(output_data, default=str))}
        except Exception:
            output_json = {"result": str(output_data)}

    try:
        from uuid import UUID
        row = ToolLog(
            business_id=UUID(business_id),
            tool_name=tool_name,
            input_json=input_data,
            output_json=output_json,
            error=error,
        )
        db.add(row)
        await db.flush()
    except Exception as exc:
        # Never let logging failures break the agent.
        log.warning("tool_log.write_failed", tool=tool_name, error=str(exc))
