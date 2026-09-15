"""Tests for scripts/provision_phones.py — the bulk Vapi number provisioning script."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import scripts.provision_phones as provision_phones
from app.models import Business


@pytest.mark.parametrize(
    ("settings_json", "expected_line"),
    [
        ({}, "Would provision: Unprovisioned Co"),
        (
            {"vapi_phone_number": "+14255550100", "vapi_phone_number_id": "pn_1"},
            "Skipped: Unprovisioned Co",
        ),
    ],
    ids=["no-number", "already-provisioned"],
)
async def test_dry_run_reports_each_business(
    engine,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    settings_json: dict[str, str],
    expected_line: str,
) -> None:
    # Regression: a loop-local `settings` (the business's settings_json)
    # shadowed the imported app settings, so main() raised UnboundLocalError on
    # its very first line and the script could not run at all.
    db.add(
        Business(
            id=uuid.uuid4(),
            name="Unprovisioned Co",
            timezone="America/Los_Angeles",
            vertical="dental",
            plan="pilot",
            settings_json=settings_json,
        )
    )
    await db.commit()

    monkeypatch.setattr("sys.argv", ["provision_phones.py", "--dry-run"])
    monkeypatch.setattr(
        provision_phones,
        "settings",
        SimpleNamespace(vapi_api_key="test-key", webhook_url="https://api.example.test"),
    )
    monkeypatch.setattr(
        provision_phones, "AsyncSessionLocal", async_sessionmaker(engine, expire_on_commit=False)
    )

    await provision_phones.main()

    output = capsys.readouterr().out
    assert expected_line in output
    assert "failed=0" in output
