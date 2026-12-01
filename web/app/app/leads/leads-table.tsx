"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { type Booking, type BookingStatus, type Conversation, type Lead } from "@/lib/api";
import { EscalationToggle } from "@/components/escalation-toggle";
import { leadDisplayStage } from "@/lib/lead-display-stage";
import { contactStageClass, contactStageLabel } from "../contacts/contact-format";

// All formatters take an explicit business timezone (`tz`). Passing undefined
// to toLocaleString falls back to the browser timezone, which is wrong for an
// owner viewing the dashboard from anywhere other than the business's local
// zone. Source of truth is businesses.timezone, plumbed through from the
// parent Server Component.
function formatDatePart(date: Date, tz: string | null) {
  return date.toLocaleDateString("en-US", {
    weekday: "short",
    month: "short",
    day: "numeric",
    timeZone: tz ?? undefined,
  });
}

function formatTimePart(date: Date, tz: string | null) {
  return date.toLocaleTimeString("en-US", {
    hour: "numeric",
    minute: "2-digit",
    timeZone: tz ?? undefined,
  });
}

function renderDateTime(iso: string | undefined, tz: string | null) {
  if (!iso) return "—";
  const date = new Date(iso);
  return (
    <span className="inline-flex flex-wrap gap-x-1.5 gap-y-0.5">
      <span className="whitespace-nowrap">{formatDatePart(date, tz)},</span>
      <span className="whitespace-nowrap">{formatTimePart(date, tz)}</span>
    </span>
  );
}

const SOURCE_LABELS: Record<string, string> = {
  web_chat: "Web Chat",
  vapi_inbound: "Voice Inbound",
  missed_call_recovery: "Missed Call",
};

function formatSource(source: string | null | undefined): string {
  if (!source) return "—";
  return SOURCE_LABELS[source] ?? source.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
}

function getLeadServiceName(lead: Partial<Lead>): string {
  const intake = lead.intake_json as { service_type?: string; service?: string } | undefined;
  return lead.service_name ?? intake?.service_type ?? intake?.service ?? "—";
}

// Lead-capture-mode intake fields set by the agent when booking is off.
type LeadCaptureIntake = {
  preferred_time?: string;
  requires_booking_followup?: boolean;
  change_request?: boolean;
  cancellation_request?: boolean;
  // Set in booking_link mode: the agent handed the customer the self-booking link.
  booking_link_shared?: boolean;
};

function getLeadCaptureIntake(lead: Partial<Lead>): LeadCaptureIntake {
  return (lead.intake_json ?? {}) as LeadCaptureIntake;
}

// Every booking status per lead (lead id -> statuses, cancelled ones included),
// so the stage pill can tell a live booking from one that was cancelled.
function buildBookingStatusesByLead(bookings: Partial<Booking>[]): Map<string, BookingStatus[]> {
  const byLead = new Map<string, BookingStatus[]>();
  for (const booking of bookings) {
    if (!booking.lead_id || !booking.status) continue;
    byLead.set(booking.lead_id, [...(byLead.get(booking.lead_id) ?? []), booking.status]);
  }
  return byLead;
}

function buildBookingsByLead(bookings: Partial<Booking>[]) {
  return [...bookings]
    .sort((a, b) => {
      const aTime = a.start_time ? new Date(a.start_time).getTime() : 0;
      const bTime = b.start_time ? new Date(b.start_time).getTime() : 0;
      return bTime - aTime;
    })
    .reduce((byLead, booking) => {
      if (booking.lead_id && !byLead.has(booking.lead_id)) {
        byLead.set(booking.lead_id, booking);
      }
      return byLead;
    }, new Map<string, Partial<Booking>>());
}

// A lead can have more than one conversation (e.g. an initial chat plus a
// later call) — most-recently-updated wins, matching what the Lead detail
// page already shows as conversations[0] (server-ordered updated_at desc).
function buildConversationByLead(conversations: Partial<Conversation>[]) {
  return [...conversations]
    .sort((a, b) => {
      const aTime = a.updated_at ? new Date(a.updated_at).getTime() : 0;
      const bTime = b.updated_at ? new Date(b.updated_at).getTime() : 0;
      return bTime - aTime;
    })
    .reduce((byLead, conv) => {
      if (conv.lead_id && !byLead.has(conv.lead_id)) {
        byLead.set(conv.lead_id, conv);
      }
      return byLead;
    }, new Map<string, Partial<Conversation>>());
}

export function LeadsTable({
  leads,
  bookings,
  conversations,
  live,
  tz,
}: {
  leads: Partial<Lead>[];
  bookings: Partial<Booking>[];
  conversations: Partial<Conversation>[];
  live: boolean;
  tz: string | null;
}) {
  const router = useRouter();
  const bookingsByLead = buildBookingsByLead(bookings);
  const bookingStatusesByLead = buildBookingStatusesByLead(bookings);
  const conversationByLead = buildConversationByLead(conversations);

  return (
    <table className="w-full min-w-[860px] text-sm">
      <thead className="bg-slate-50 text-left text-xs uppercase tracking-wide text-slate-500">
        <tr>
          <th className="px-5 py-3 font-medium">Customer</th>
          <th className="px-5 py-3 font-medium">Address</th>
          <th className="px-5 py-3 font-medium">Stage</th>
          <th className="px-5 py-3 font-medium">Source</th>
          <th className="px-5 py-3 font-medium">Service</th>
          <th className="px-5 py-3 font-medium">Booking</th>
          <th className="px-5 py-3 font-medium">Needs Human</th>
          <th className="px-5 py-3 font-medium">Created</th>
        </tr>
      </thead>
      <tbody className="divide-y divide-slate-100">
        {leads.map((lead) => {
          const booking = lead.id ? bookingsByLead.get(lead.id) : undefined;
          const conversation = lead.id ? conversationByLead.get(lead.id) : undefined;
          const stage = leadDisplayStage(lead.stage ?? "new", (lead.id && bookingStatusesByLead.get(lead.id)) || []);
          return (
            <tr
              key={lead.id}
              className="cursor-pointer hover:bg-slate-50"
              onClick={() => lead.id && live && router.push(`/leads/${lead.id}`)}
            >
              <td className="px-5 py-3">
                <div className="font-medium text-slate-800">
                  {lead.customer?.name ?? "—"}
                </div>
                {lead.customer?.phone && (
                  <div className="text-xs text-slate-400 mt-0.5">
                    {lead.customer.phone}
                  </div>
                )}
              </td>
              <td className="px-5 py-3 text-slate-600 text-sm">
                {lead.customer?.address ?? "—"}
              </td>
              <td className="px-5 py-3">
                <span className={`rounded-full px-2 py-0.5 text-xs font-medium ${contactStageClass[stage]}`}>
                  {contactStageLabel[stage]}
                </span>
              </td>
              <td className="px-5 py-3 text-slate-600">
                {formatSource(lead.source)}
              </td>
              <td className="px-5 py-3 text-slate-700">
                {getLeadServiceName(lead)}
              </td>
              <td className="px-5 py-3 font-mono text-xs text-slate-500">
                {booking?.id && live ? (
                  <Link
                    href={`/bookings#booking-${booking.id}`}
                    className="underline underline-offset-2 hover:text-slate-800"
                    onClick={(e) => e.stopPropagation()}
                  >
                    {booking.id.slice(0, 8)}
                  </Link>
                ) : (() => {
                  // No booking row exists. If the agent captured this in
                  // lead-capture mode, show a "needs booking" badge plus the
                  // customer's preferred time so the owner can act on it.
                  const intake = getLeadCaptureIntake(lead);
                  if (intake.requires_booking_followup) {
                    return (
                      <div className="flex flex-col gap-1">
                        <span className="inline-flex w-fit rounded-full bg-amber-50 px-2 py-0.5 text-[10px] font-semibold uppercase text-amber-700">
                          {intake.cancellation_request
                            ? "Cancel request"
                            : intake.change_request
                              ? "Change request"
                              : "Needs booking"}
                        </span>
                        {intake.preferred_time && (
                          <span className="font-sans text-[11px] normal-case text-slate-500">
                            Prefers: {intake.preferred_time}
                          </span>
                        )}
                      </div>
                    );
                  }
                  // booking_link mode: the customer was handed the self-booking
                  // link to pick their own time.
                  if (intake.booking_link_shared) {
                    return (
                      <span className="inline-flex w-fit rounded-full bg-emerald-50 px-2 py-0.5 text-[10px] font-semibold uppercase text-emerald-700">
                        Booking link sent
                      </span>
                    );
                  }
                  return "—";
                })()}
              </td>
              <td className="px-5 py-3" onClick={(e) => e.stopPropagation()}>
                <EscalationToggle
                  conversationId={conversation?.id ?? null}
                  status={conversation?.escalation_status}
                  trigger={conversation?.escalation_trigger}
                  reason={conversation?.escalation_reason}
                  size="sm"
                />
              </td>
              <td className="px-5 py-3 text-xs text-slate-500">
                {renderDateTime(lead.created_at, tz)}
              </td>
            </tr>
          );
        })}
        {leads.length === 0 && (
          <tr>
            <td colSpan={8} className="px-5 py-8 text-center text-sm text-slate-400">
              No leads yet.
            </td>
          </tr>
        )}
      </tbody>
    </table>
  );
}
