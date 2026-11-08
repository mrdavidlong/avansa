from .booking_tools import cancel_booking, create_booking, get_availability, reschedule_booking
from .lead_tools import (
    create_lead,
    update_customer_contact,
    update_lead_change_request,
    update_lead_intake,
)
from .messaging import handoff_to_human, send_booking_link
from .transfer import transfer_to_team
from .search_knowledge import search_knowledge


def get_tools(mode: str = "calendar") -> list:
    """Return the agent toolset for a business's booking_mode.

    See app.models.BOOKING_MODES for the modes. In the three non-calendar modes
    the agent must not offer or create appointments — it captures the request on
    a lead and uses update_lead_change_request for any reschedule/cancel intent.
    The booking_link mode additionally exposes send_booking_link so the agent can
    text the owner's self-scheduling link.
    """
    base = [
        search_knowledge,
        create_lead,
        update_lead_intake,
        update_customer_contact,
        handoff_to_human,
    ]
    if mode == "calendar":
        return base + [
            get_availability,
            create_booking,
            reschedule_booking,
            cancel_booking,
        ]
    if mode == "booking_link":
        base.append(send_booking_link)
    # none / preferred_time / booking_link all share the lead-capture change tool.
    return base + [update_lead_change_request]


# Back-compat: full toolset. Prefer get_tools() at call sites.
ALL_TOOLS = get_tools(mode="calendar")

__all__ = [
    "ALL_TOOLS",
    "cancel_booking",
    "create_booking",
    "create_lead",
    "get_availability",
    "get_tools",
    "handoff_to_human",
    "reschedule_booking",
    "search_knowledge",
    "send_booking_link",
    "transfer_to_team",
    "update_customer_contact",
    "update_lead_change_request",
    "update_lead_intake",
]
