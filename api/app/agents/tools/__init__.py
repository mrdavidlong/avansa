from .booking_tools import cancel_booking, create_booking, get_availability, reschedule_booking
from .lead_tools import create_lead, update_lead_change_request, update_lead_intake
from .messaging import handoff_to_human
from .search_knowledge import search_knowledge


def get_tools(booking_enabled: bool = True) -> list:
    """Return the agent toolset based on the per-business booking flag.

    When booking is disabled the agent must not offer or create appointments;
    it captures preferred_time onto a lead and uses update_lead_change_request
    for any reschedule/cancel intent.
    """
    base = [
        search_knowledge,
        create_lead,
        update_lead_intake,
        handoff_to_human,
    ]
    if booking_enabled:
        return base + [
            get_availability,
            create_booking,
            reschedule_booking,
            cancel_booking,
        ]
    return base + [update_lead_change_request]


# Back-compat: full toolset. Prefer get_tools() at call sites.
ALL_TOOLS = get_tools(booking_enabled=True)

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
    "update_lead_change_request",
    "update_lead_intake",
]
