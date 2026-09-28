"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { type Booking, type Conversation } from "@/lib/api";
import { EscalationToggle } from "@/components/escalation-toggle";

// All formatters take an explicit `tz` (IANA timezone of the owning business)
// so the dashboard renders booking times in business-local. Passing `undefined`
// to toLocaleString falls back to the browser timezone, which would be wrong
// for an owner viewing their dashboard while traveling, AND would mismatch
// the server-rendered detail page (which uses business_timezone). Keeping
// list + detail in the same zone matters for owner sanity.
function formatDatePart(date: Date, tz: string | null | undefined) {
  return date.toLocaleDateString(undefined, {
    weekday: "short",
    month: "short",
    day: "numeric",
    timeZone: tz ?? undefined,
  });
}

function formatTimePart(date: Date, tz: string | null | undefined) {
  return date.toLocaleTimeString(undefined, {
    hour: "numeric",
    minute: "2-digit",
    timeZone: tz ?? undefined,
  });
}

function renderRange(start: string | undefined, end: string | undefined, tz: string | null | undefined) {
  if (!start || !end) return "—";
  const s = new Date(start);
  const e = new Date(end);
  return (
    <span className="inline-flex flex-wrap gap-x-1.5 gap-y-0.5">
      <span className="whitespace-nowrap">{formatDatePart(s, tz)},</span>
      <span className="whitespace-nowrap">
        {formatTimePart(s, tz)}–{formatTimePart(e, tz)}
      </span>
    </span>
  );
}

function renderCreated(iso: string | undefined, tz: string | null | undefined) {
  if (!iso) return "—";
  const date = new Date(iso);
  return (
    <span className="inline-flex flex-wrap gap-x-1.5 gap-y-0.5">
      <span className="whitespace-nowrap">{formatDatePart(date, tz)},</span>
      <span className="whitespace-nowrap">{formatTimePart(date, tz)}</span>
    </span>
  );
}

// A lead can have more than one conversation — most-recently-updated wins.
// Same join pattern as leads-table.tsx's buildConversationByLead, keyed off
// booking.lead_id since a Booking has no direct conversation link.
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

export function BookingsTable({
  bookings,
  conversations,
  live,
  activeView,
}: {
  bookings: Partial<Booking>[];
  conversations: Partial<Conversation>[];
  live: boolean;
  activeView: string;
}) {
  const router = useRouter();
  const conversationByLead = buildConversationByLead(conversations);

  return (
    <table className="w-full min-w-[1080px] text-sm">
      <thead className="bg-slate-50 text-left text-xs uppercase tracking-wide text-slate-500">
        <tr>
          <th className="px-5 py-3 font-medium">Customer</th>
          <th className="px-5 py-3 font-medium">Address</th>
          <th className="px-5 py-3 font-medium">Service</th>
          <th className="px-5 py-3 font-medium">Provider</th>
          <th className="px-5 py-3 font-medium">Lead</th>
          <th className="w-60 px-5 py-3 font-medium">When</th>
          <th className="px-5 py-3 font-medium">Created</th>
          <th className="px-5 py-3 font-medium">Status</th>
          <th className="px-5 py-3 font-medium">Sync</th>
          <th className="px-5 py-3 font-medium">System</th>
          <th className="px-5 py-3 font-medium">Needs Human</th>
        </tr>
      </thead>
      <tbody className="divide-y divide-slate-100">
        {bookings.length === 0 ? (
          <tr>
            <td colSpan={11} className="px-5 py-8 text-center text-sm text-slate-400">
              No {activeView} bookings.
            </td>
          </tr>
        ) : bookings.map((b) => {
          const conversation = b.lead_id ? conversationByLead.get(b.lead_id) : undefined;
          return (
          <tr
            key={b.id}
            id={b.id ? `booking-${b.id}` : undefined}
            className="scroll-mt-24 cursor-pointer hover:bg-slate-50 target:bg-blue-50"
            onClick={() => b.id && live && router.push(`/bookings/${b.id}`)}
          >
            <td className="px-5 py-3 text-slate-700">
              <div className="font-medium text-slate-800">
                {b.customer_name ?? "—"}
              </div>
              {b.customer_phone && (
                <div className="mt-0.5 text-xs text-slate-400">
                  {b.customer_phone}
                </div>
              )}
            </td>
            <td className="px-5 py-3 text-slate-600">
              {b.customer_address ?? "—"}
            </td>
            <td className="px-5 py-3 text-slate-700">
              {b.service_name ?? "—"}
            </td>
            <td className="px-5 py-3 text-slate-700">
              {b.provider_name ?? "—"}
            </td>
            <td className="px-5 py-3 font-mono text-xs text-slate-500">
              {b.lead_id && live ? (
                <Link
                  href={`/leads/${b.lead_id}`}
                  className="underline underline-offset-2 hover:text-slate-800"
                  onClick={(e) => e.stopPropagation()}
                >
                  {b.lead_id.slice(0, 8)}
                </Link>
              ) : b.lead_id ? (
                b.lead_id.slice(0, 8)
              ) : (
                "—"
              )}
            </td>
            <td className="w-60 px-5 py-3 text-slate-700">
              {renderRange(b.start_time, b.end_time, b.business_timezone)}
            </td>
            <td className="px-5 py-3 text-slate-600">
              {renderCreated(b.created_at, b.business_timezone)}
            </td>
            <td className="px-5 py-3">
              <span className="rounded-full bg-blue-50 px-2 py-0.5 text-[10px] font-semibold uppercase text-blue-700">
                {b.status}
              </span>
            </td>
            <td className="px-5 py-3">
              {!b.sync_status ? (
                <span className="text-xs text-slate-400">—</span>
              ) : (
                <span
                  title={b.sync_status === "error" && b.sync_error_reason ? b.sync_error_reason : undefined}
                  className={`rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase ${
                    b.sync_status === "synced"
                      ? "bg-emerald-50 text-emerald-700"
                      : b.sync_status === "error"
                      ? "cursor-help bg-rose-50 text-rose-700"
                      : "bg-amber-50 text-amber-700"
                  }`}
                >
                  {b.sync_status}
                </span>
              )}
            </td>
            <td className="px-5 py-3 text-slate-600">
              {b.external_system ?? "—"}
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
          </tr>
          );
        })}
      </tbody>
    </table>
  );
}
