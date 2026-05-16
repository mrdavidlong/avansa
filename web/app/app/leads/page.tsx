import Link from "next/link";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page-header";
import { type Booking, type Lead } from "@/lib/api";
import { serverApi } from "@/lib/server-api";

function formatDatePart(date: Date) {
  return date.toLocaleDateString("en-US", {
    weekday: "short",
    month: "short",
    day: "numeric",
  });
}

function formatTimePart(date: Date) {
  return date.toLocaleTimeString("en-US", {
    hour: "numeric",
    minute: "2-digit",
  });
}

function renderDateTime(iso: string | undefined) {
  if (!iso) return "—";
  const date = new Date(iso);
  return (
    <span className="inline-flex flex-wrap gap-x-1.5 gap-y-0.5">
      <span className="whitespace-nowrap">{formatDatePart(date)},</span>
      <span className="whitespace-nowrap">{formatTimePart(date)}</span>
    </span>
  );
}

const stageBadgeClass: Record<string, string> = {
  new: "bg-slate-100 text-slate-700",
  qualified: "bg-emerald-50 text-emerald-700",
  booked: "bg-blue-50 text-blue-700",
  closed_won: "bg-emerald-50 text-emerald-700",
  closed_lost: "bg-slate-100 text-slate-500",
};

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

// Demo data shown when the API isn't reachable yet (i.e. local dev without
// the backend running).
const demoLeads: Partial<Lead>[] = [
  {
    id: "demo-1",
    stage: "qualified",
    source: "vapi_inbound",
    intake_json: { service: "AC tune-up" },
    customer: { id: "c1", name: "Tom Johnson", phone: "(206) 555-0101", address: "412 Pine St, Seattle, WA 98101" },
  },
  {
    id: "demo-2",
    stage: "new",
    source: "web_chat",
    intake_json: { service: "Furnace repair" },
    customer: { id: "c2", name: "Sarah Park", phone: "(425) 555-0188", address: "88 Bellevue Way, Bellevue, WA 98004" },
  },
  {
    id: "demo-3",
    stage: "booked",
    source: "missed_call_recovery",
    intake_json: { service: "AC repair" },
    customer: { id: "c3", name: "James Rivera", phone: "(425) 555-0234", address: "210 Kirkland Ave, Kirkland, WA 98033" },
  },
];

async function getLeads(): Promise<{
  leads: Partial<Lead>[];
  bookings: Partial<Booking>[];
  live: boolean;
}> {
  try {
    const sapi = serverApi();
    const [leads, bookings] = await Promise.all([
      sapi.listLeads(),
      sapi.listBookings(false),
    ]);
    return { leads, bookings, live: true };
  } catch {
    return { leads: demoLeads, bookings: [], live: false };
  }
}

export default async function LeadsPage() {
  const { leads, bookings, live } = await getLeads();
  const bookingsByLead = buildBookingsByLead(bookings);

  return (
    <div>
      <PageHeader
        title="Leads"
        description="Inbound opportunities with qualification status."
      />

      {!live ? (
        <div className="mb-4 rounded-md border border-amber-200 bg-amber-50 px-4 py-2 text-xs text-amber-700">
          Showing demo data — start the API (<code>make dev</code> in
          <code className="mx-1">api/</code>) to see real leads.
        </div>
      ) : null}

      <Card>
        <CardHeader>
          <h2 className="text-sm font-semibold text-slate-900">
            All leads ({leads.length})
          </h2>
        </CardHeader>
        <CardContent className="p-0">
          <div className="overflow-x-auto">
          <table className="w-full min-w-[860px] text-sm">
            <thead className="bg-slate-50 text-left text-xs uppercase tracking-wide text-slate-500">
              <tr>
                <th className="px-5 py-3 font-medium">Customer</th>
                <th className="px-5 py-3 font-medium">Address</th>
                <th className="px-5 py-3 font-medium">Stage</th>
                <th className="px-5 py-3 font-medium">Source</th>
                <th className="px-5 py-3 font-medium">Service</th>
                <th className="px-5 py-3 font-medium">Booking</th>
                <th className="px-5 py-3 font-medium">Created</th>
                <th className="px-5 py-3 font-medium"></th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {leads.map((lead) => {
                const booking = lead.id ? bookingsByLead.get(lead.id) : undefined;

                return (
                  <tr key={lead.id} className="hover:bg-slate-50">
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
                      <span
                        className={`rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase ${
                          stageBadgeClass[lead.stage ?? "new"] ?? ""
                        }`}
                      >
                        {lead.stage}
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
                        >
                          {booking.id.slice(0, 8)}
                        </Link>
                      ) : (
                        "—"
                      )}
                    </td>
                    <td className="px-5 py-3 text-xs text-slate-500">
                      {renderDateTime(lead.created_at)}
                    </td>
                    <td className="px-5 py-3">
                      <Link
                        href={`/leads/${lead.id}`}
                        className="text-xs text-slate-400 hover:text-slate-700 hover:underline"
                      >
                        View →
                      </Link>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
