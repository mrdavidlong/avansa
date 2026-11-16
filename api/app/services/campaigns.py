"""One-off email campaigns to a business's contacts (Contacts M6).

"Bring past customers back to book": the owner picks contacts with the same
filters as the Contacts page, writes one email (the AI can draft it), and
sends. Replies reach the AI like any customer email (M5).

The consent rules from docs/plans/contacts-and-campaigns.md are enforced here,
not left to the owner:
- Email only (this module never texts).
- No campaign without the business's mailing address, which goes in every
  footer with "This is a promotional email" and a one-click unsubscribe.
- Never to anyone on the business's unsubscribe list, or hidden as spam.
- At most one campaign email per address per WEEKLY_LIMIT.
- Sent only between SEND_WINDOW_START and SEND_WINDOW_END in the business's
  time zone; batches outside it wait for the next morning.
- Spam complaints above COMPLAINT_PAUSE_RATE pause the business's campaigns.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.core.database import AsyncSessionLocal
from app.models import Business, Campaign, CampaignRecipient, EmailUnsubscribe
from app.services import scheduler
from app.services.contacts import CONTACT_STAGES, contacts_subquery
from app.services.customer_email import (
    UnsubscribeLinkError,
    customer_email_enabled,
    send_customer_email,
    unsubscribe_url,
)
from app.services.scheduler import DueTask, Outcome

log = structlog.get_logger()

# At most one campaign email per address in this window.
WEEKLY_LIMIT = timedelta(days=7)
# Campaign email goes out only between these local hours (business time zone).
SEND_WINDOW_START = time(9, 0)
SEND_WINDOW_END = time(20, 0)
# Emails sent per scheduler run, and the pause between runs, to stay well
# inside Resend's rate limit and spread a big send out.
BATCH_SIZE = 50
BATCH_INTERVAL = timedelta(minutes=1)
# Gmail's spam-complaint threshold: above it, the business's campaigns pause.
COMPLAINT_PAUSE_RATE = 0.003
# The scheduler job that sends a campaign's next batch.
CAMPAIGN_BATCH_KIND = "send_campaign_batch"
# settings_json keys: the mailing address for the footer (CAN-SPAM), and a
# business-wide pause after too many complaints ({"at": iso, "reason": text}).
MAILING_ADDRESS_KEY = "mailing_address"
CAMPAIGNS_PAUSED_KEY = "campaigns_paused"


class CampaignError(ValueError):
    """A campaign that can't be created or resumed as asked; the message is shown to the owner."""


@dataclass(frozen=True)
class CampaignFilters:
    """Which contacts a campaign goes to: the Contacts page's filters plus "no job lately"."""

    stage: str | None = None  # one of CONTACT_STAGES
    customers_only: bool = False  # only contacts with the Customer badge
    lost_reason: str | None = None  # only Lost leads with this reason (app.models.LOST_REASONS)
    no_job_in_days: int | None = None  # last job longer ago than this, or never
    source: str | None = None  # conversation | import | owner

    def as_json(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if v not in (None, False)}


@dataclass
class RecipientSelection:
    """Who a campaign would reach, and who it leaves out and why."""

    recipients: list[tuple[UUID, str, str | None]] = field(
        default_factory=list
    )  # (contact id, email, first name)
    matching: int = 0  # contacts matching the filters
    no_email: int = 0  # matching, but no email address
    unsubscribed: int = 0  # on the unsubscribe list
    recently_emailed: int = 0  # got a campaign email within WEEKLY_LIMIT


def mailing_address(business: Business) -> str | None:
    """The business's mailing address for the footer, or None if not set."""
    value = (business.settings_json or {}).get(MAILING_ADDRESS_KEY)
    return value.strip() if isinstance(value, str) and value.strip() else None


def paused_reason(business: Business) -> str | None:
    """Why the business's campaigns are paused, or None when they aren't."""
    pause = (business.settings_json or {}).get(CAMPAIGNS_PAUSED_KEY)
    return str(pause.get("reason") or "Paused") if isinstance(pause, dict) else None


def _set_setting(business: Business, key: str, value: Any) -> None:
    settings_json = dict(business.settings_json or {})
    if value is None:
        settings_json.pop(key, None)
    else:
        settings_json[key] = value
    business.settings_json = settings_json
    flag_modified(business, "settings_json")


def set_mailing_address(business: Business, address: str | None) -> None:
    """Save (or clear) the mailing address. The caller commits."""
    _set_setting(business, MAILING_ADDRESS_KEY, (address or "").strip() or None)


async def select_recipients(
    db: AsyncSession, business_id: UUID, filters: CampaignFilters, now: datetime
) -> RecipientSelection:
    """Pick a campaign's recipients from the contacts matching `filters`.

    Leaves out contacts hidden as spam/vendors, contacts with no email,
    addresses on the unsubscribe list, and addresses that got a campaign
    email within WEEKLY_LIMIT. One email per address, even if two contacts
    share it.

    Raises:
        CampaignError: an unknown stage.
    """
    if filters.stage is not None and filters.stage not in CONTACT_STAGES:
        raise CampaignError("Unknown stage.")
    contacts = contacts_subquery(business_id)
    stmt = select(contacts.c.id, contacts.c.email, contacts.c.name).where(~contacts.c.is_filtered)
    if filters.stage:
        stmt = stmt.where(contacts.c.stage == filters.stage)
    if filters.customers_only:
        stmt = stmt.where(contacts.c.is_customer)
    if filters.lost_reason:
        stmt = stmt.where(contacts.c.stage == "lost", contacts.c.lost_reason == filters.lost_reason)
    if filters.no_job_in_days:
        cutoff = now - timedelta(days=filters.no_job_in_days)
        stmt = stmt.where((contacts.c.last_job_at.is_(None)) | (contacts.c.last_job_at < cutoff))
    if filters.source:
        stmt = stmt.where(contacts.c.source == filters.source)
    rows = (await db.execute(stmt.order_by(contacts.c.created_at))).all()

    unsubscribed = set(
        (
            await db.execute(
                select(EmailUnsubscribe.email).where(EmailUnsubscribe.business_id == business_id)
            )
        ).scalars()
    )
    recent = set(
        (
            await db.execute(
                select(CampaignRecipient.email).where(
                    CampaignRecipient.business_id == business_id,
                    CampaignRecipient.status == "sent",
                    CampaignRecipient.sent_at >= now - WEEKLY_LIMIT,
                )
            )
        ).scalars()
    )
    selection = RecipientSelection(matching=len(rows))
    seen: set[str] = set()
    for contact_id, raw_email, name in rows:
        email = (raw_email or "").strip().lower()
        if not email:
            selection.no_email += 1
        elif email in unsubscribed:
            selection.unsubscribed += 1
        elif email in recent:
            selection.recently_emailed += 1
        elif email not in seen:
            seen.add(email)
            first_name = name.split()[0] if name and name.strip() else None
            selection.recipients.append((contact_id, email, first_name))
    return selection


def campaign_footer(business: Business, address: str, link: str) -> str:
    """The footer every campaign email ends with (CAN-SPAM: ad notice, postal address, unsubscribe)."""
    return (
        f"This is a promotional email from {business.name}. You're getting it because "
        "you've worked with or contacted us.\n"
        f"{business.name} · {address}\n"
        f"Unsubscribe (one click, no login): {link}"
    )


def compose_email(
    business: Business, body: str, first_name: str | None, address: str, link: str
) -> str:
    """The text a recipient gets: greeting, the owner's text, the business name, the footer."""
    greeting = f"Hi {first_name}," if first_name else "Hi,"
    return f"{greeting}\n\n{body.strip()}\n\n{business.name}\n\n—\n{campaign_footer(business, address, link)}"


def next_send_time(business: Business, now: datetime) -> datetime:
    """`now` if it's within the business's send window, else the next window's start (UTC)."""
    zone = ZoneInfo(business.timezone or "America/Los_Angeles")
    local = now.astimezone(zone)
    if SEND_WINDOW_START <= local.time() < SEND_WINDOW_END:
        return now
    start_day = (
        local.date() if local.time() < SEND_WINDOW_START else local.date() + timedelta(days=1)
    )
    return datetime.combine(start_day, SEND_WINDOW_START, tzinfo=zone).astimezone(UTC)


async def create_campaign(
    db: AsyncSession,
    business: Business,
    *,
    user_id: UUID,
    user_email: str,
    subject: str,
    body: str,
    filters: CampaignFilters,
    now: datetime | None = None,
) -> Campaign:
    """Create a campaign, snapshot its recipients, and book its first batch.

    Raises:
        CampaignError: email isn't set up, no mailing address, campaigns are
            paused, an empty subject or body, or nobody to send to.
    """
    now = now or datetime.now(UTC)
    if not customer_email_enabled():
        raise CampaignError("Customer email isn't set up yet.")
    address = mailing_address(business)
    if address is None:
        raise CampaignError(
            "Add your business's mailing address first. It goes in every campaign email."
        )
    reason = paused_reason(business)
    if reason is not None:
        raise CampaignError(f"Campaigns are paused: {reason}")
    if not subject.strip() or not body.strip():
        raise CampaignError("Write a subject and a message.")
    selection = await select_recipients(db, business.id, filters, now)
    if not selection.recipients:
        raise CampaignError("Nobody to send to with these filters.")

    campaign = Campaign(
        business_id=business.id,
        created_by_user_id=user_id,
        created_by_email=user_email,
        subject=subject.strip(),
        body=body.strip(),
        filters_json=filters.as_json(),
        status="sending",
        recipients_count=len(selection.recipients),
        skipped_count=selection.no_email + selection.unsubscribed + selection.recently_emailed,
    )
    db.add(campaign)
    await db.flush()
    for contact_id, email, first_name in selection.recipients:
        db.add(
            CampaignRecipient(
                campaign_id=campaign.id,
                business_id=business.id,
                customer_id=contact_id,
                email=email,
                first_name=first_name,
            )
        )
    await scheduler.schedule(
        db,
        CAMPAIGN_BATCH_KIND,
        next_send_time(business, now),
        {"campaign_id": str(campaign.id)},
        business_id=business.id,
    )
    await db.flush()
    log.info("campaign.created", campaign_id=str(campaign.id), recipients=campaign.recipients_count)
    return campaign


async def send_batch(task: DueTask) -> Outcome:
    """Scheduler handler: send the campaign's next batch, then book the next one or finish.

    Re-checks everything at send time, since things change while a big
    campaign is going out: the campaign or the business may be paused, the
    hour may have passed the send window, and an address may have
    unsubscribed or been emailed by another campaign.
    """
    campaign_id = UUID(task.payload["campaign_id"])
    now = datetime.now(UTC)
    async with AsyncSessionLocal() as db:
        campaign = await db.get(Campaign, campaign_id)
        if campaign is None or campaign.status != "sending":
            return Outcome("skipped", "campaign not sending")
        business = await db.get(Business, campaign.business_id)
        if business is None:
            return Outcome("skipped", "business gone")
        reason = paused_reason(business)
        if reason is not None:
            campaign.status, campaign.paused_reason = "paused", reason
            await db.commit()
            return Outcome("skipped", "business campaigns paused")
        address = mailing_address(business)
        if address is None:
            campaign.status, campaign.paused_reason = "paused", "The mailing address was removed."
            await db.commit()
            return Outcome("skipped", "no mailing address")
        start = next_send_time(business, now)
        if start > now:
            await scheduler.schedule(
                db, CAMPAIGN_BATCH_KIND, start, task.payload, business_id=business.id
            )
            await db.commit()
            return Outcome("skipped", "outside the send window; moved to the next morning")

        pending = list(
            (
                await db.execute(
                    select(CampaignRecipient)
                    .where(
                        CampaignRecipient.campaign_id == campaign.id,
                        CampaignRecipient.status == "pending",
                    )
                    .order_by(CampaignRecipient.created_at)
                    .limit(BATCH_SIZE)
                )
            ).scalars()
        )
        sent = skipped = 0
        for recipient in pending:
            skip = await _skip_reason(db, business.id, campaign.id, recipient.email, now)
            if skip is None:
                try:
                    link = unsubscribe_url(business.id, recipient.email)
                except UnsubscribeLinkError as exc:
                    campaign.status, campaign.paused_reason = (
                        "paused",
                        f"Email isn't fully set up: {exc}",
                    )
                    break
                text = compose_email(business, campaign.body, recipient.first_name, address, link)
                result = await send_customer_email(
                    db, business, recipient.email, campaign.subject, text, campaign_id=campaign.id
                )
                if result.status == "sent":
                    recipient.status, recipient.resend_id, recipient.sent_at = (
                        "sent",
                        result.id,
                        now,
                    )
                    sent += 1
                    continue
                skip = "unsubscribed" if result.status == "unsubscribed" else "send_error"
            recipient.status = "failed" if skip == "send_error" else "skipped"
            recipient.skip_reason = skip
            skipped += 1
        campaign.sent_count += sent
        campaign.skipped_count += skipped
        remaining = (
            await db.execute(
                select(func.count())
                .select_from(CampaignRecipient)
                .where(
                    CampaignRecipient.campaign_id == campaign.id,
                    CampaignRecipient.status == "pending",
                )
            )
        ).scalar_one()
        if campaign.status == "sending":
            if remaining:
                await scheduler.schedule(
                    db,
                    CAMPAIGN_BATCH_KIND,
                    now + BATCH_INTERVAL,
                    task.payload,
                    business_id=business.id,
                )
            else:
                campaign.status, campaign.finished_at = "sent", now
        await db.commit()
    return Outcome("done", f"sent {sent}, skipped {skipped}, {remaining} left")


async def _skip_reason(
    db: AsyncSession, business_id: UUID, campaign_id: UUID, email: str, now: datetime
) -> str | None:
    """Why this address must not get the email now, or None to send."""
    unsubscribed = (
        await db.execute(
            select(EmailUnsubscribe.id).where(
                EmailUnsubscribe.business_id == business_id, EmailUnsubscribe.email == email
            )
        )
    ).first()
    if unsubscribed is not None:
        return "unsubscribed"
    recent = (
        await db.execute(
            select(CampaignRecipient.id).where(
                CampaignRecipient.business_id == business_id,
                CampaignRecipient.email == email,
                CampaignRecipient.status == "sent",
                CampaignRecipient.campaign_id != campaign_id,
                CampaignRecipient.sent_at >= now - WEEKLY_LIMIT,
            )
        )
    ).first()
    return "recently_emailed" if recent is not None else None


async def record_campaign_event(
    db: AsyncSession, business: Business, campaign_id: UUID, reason: str
) -> None:
    """Count a bounce or complaint against its campaign; pause the business's campaigns
    when complaints pass COMPLAINT_PAUSE_RATE of what it sent. The caller commits.

    Args:
        db: The session.
        business: The sending business (from the event's tag).
        campaign_id: From the event's campaign_id tag.
        reason: "bounce" or "complaint".
    """
    campaign = await db.get(Campaign, campaign_id)
    if campaign is None or campaign.business_id != business.id:
        return
    if reason == "bounce":
        campaign.bounce_count += 1
        await db.flush()
        return
    campaign.complaint_count += 1
    rate = campaign.complaint_count / max(campaign.sent_count, 1)
    if rate > COMPLAINT_PAUSE_RATE and paused_reason(business) is None:
        reason_text = (
            f'{campaign.complaint_count} people marked "{campaign.subject}" as spam, more than '
            "Gmail allows. Review your list and message before sending again."
        )
        _set_setting(
            business,
            CAMPAIGNS_PAUSED_KEY,
            {"at": datetime.now(UTC).isoformat(), "reason": reason_text},
        )
        await db.execute(
            update(Campaign)
            .where(Campaign.business_id == business.id, Campaign.status == "sending")
            .values(status="paused", paused_reason=reason_text)
            .execution_options(synchronize_session=False)
        )
        log.warning(
            "campaign.paused_for_complaints",
            business_id=str(business.id),
            campaign_id=str(campaign_id),
        )
    await db.flush()


async def resume_campaigns(
    db: AsyncSession, business: Business, campaign: Campaign | None, now: datetime
) -> None:
    """The owner resumes: clear the business pause, and restart `campaign` if given. The caller commits.

    Raises:
        CampaignError: the campaign is already finished.
    """
    _set_setting(business, CAMPAIGNS_PAUSED_KEY, None)
    if campaign is None:
        return
    if campaign.status == "sent":
        raise CampaignError("That campaign already finished.")
    campaign.status, campaign.paused_reason = "sending", None
    await scheduler.schedule(
        db,
        CAMPAIGN_BATCH_KIND,
        next_send_time(business, now),
        {"campaign_id": str(campaign.id)},
        business_id=business.id,
    )
    await db.flush()


def register_jobs() -> None:
    """Register the batch sender with the scheduler.

    Not `rerun_if_cut_off`: a batch cut off by a restart may already have
    emailed people, and emailing them twice is worse than a late finish. The
    campaign shows its remaining count and the owner can resume it.
    """
    scheduler.register(CAMPAIGN_BATCH_KIND, send_batch)
