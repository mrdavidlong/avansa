"""v1 API router. Mounts all sub-routers."""

from fastapi import APIRouter

from app.api.v1 import (
    admin,
    agents,
    alerts,
    availability,
    bookings,
    business,
    calendar,
    campaigns,
    chat,
    claims,
    contacts,
    conversations,
    email,
    followups,
    integrations,
    knowledge,
    leads,
    me,
    overview,
    providers,
    services,
    sms,
    team,
    transfer,
    vapi,
)

api_v1 = APIRouter()
api_v1.include_router(overview.router, prefix="/overview", tags=["overview"])
api_v1.include_router(business.router, prefix="/business", tags=["business"])
api_v1.include_router(conversations.router, prefix="/conversations", tags=["conversations"])
api_v1.include_router(leads.router, prefix="/leads", tags=["leads"])
api_v1.include_router(contacts.router, prefix="/contacts", tags=["contacts"])
api_v1.include_router(email.router, prefix="/email", tags=["email"])
api_v1.include_router(campaigns.router, prefix="/campaigns", tags=["campaigns"])
api_v1.include_router(bookings.router, prefix="/bookings", tags=["bookings"])
api_v1.include_router(availability.router, prefix="/availability", tags=["availability"])
api_v1.include_router(calendar.router, prefix="/calendar", tags=["calendar"])
api_v1.include_router(followups.router, prefix="/followups", tags=["followups"])
api_v1.include_router(me.router, prefix="/me", tags=["me"])
api_v1.include_router(admin.router, prefix="/admin", tags=["admin"])
api_v1.include_router(chat.router, prefix="/chat", tags=["chat"])
api_v1.include_router(agents.router, prefix="/agents", tags=["agents"])
api_v1.include_router(services.router, prefix="/services", tags=["services"])
api_v1.include_router(providers.router, prefix="/providers", tags=["providers"])
api_v1.include_router(vapi.router, prefix="/vapi", tags=["vapi"])
api_v1.include_router(sms.router, prefix="/sms", tags=["sms"])
api_v1.include_router(team.router, prefix="/team", tags=["team"])
api_v1.include_router(alerts.router, prefix="/alerts", tags=["alerts"])
api_v1.include_router(claims.router, prefix="/claims", tags=["claims"])
api_v1.include_router(transfer.router, prefix="/transfer", tags=["transfer"])
api_v1.include_router(integrations.router, prefix="/integrations", tags=["integrations"])
api_v1.include_router(knowledge.router, prefix="/knowledge", tags=["knowledge"])
