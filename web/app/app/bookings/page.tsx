import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page-header";
import { type Booking } from "@/lib/api";
import { serverApi } from "@/lib/server-api";
import Link from "next/link";

const demoBookings: Partial<Booking>[] = [
  {
    id: "demo-apt-1",
    lead_id: "demo-lead-1",
    customer_name: "Tom Johnson",
    customer_phone: "(206) 555-0101",
    customer_address: "412 Pine St, Seattle, WA 98101",
    service_name: "AC tune-up",
    provider_name: "Mike Patterson",
    start_time: new Date(Date.now() + 86400000).toISOString(),
    end_time: new Date(Date.now() + 86400000 + 5400000).toISOString(),
    created_at: new Date(Date.now() - 3600000).toISOString(),
    status: "scheduled",
    sync_status: "synced",
    external_system: "google_calendar",
  },
  {
    id: "demo-apt-2",
    lead_id: "demo-lead-2",
    customer_name: "Sarah Park",
    customer_phone: "(425) 555-0188",
    customer_address: "88 Bellevue Way, Bellevue, WA 98004",
    service_name: "Furnace repair",
    provider_name: "Carlos Reyes",
    start_time: new Date(Date.now() + 172800000).toISOString(),
    end_time: new Date(Date.now() + 172800000 + 3600000).toISOString(),
    created_at: new Date(Date.now() - 7200000).toISOString(),
    status: "scheduled",
    sync_status: "pending",
    external_system: "google_calendar",
  },
  {
    id: "demo-apt-3",
    lead_id: "demo-lead-3",
    customer_name: "Mina Lee",
    customer_phone: "(206) 555-0144",
    customer_address: "1901 3rd Ave, Seattle, WA 98101",
    service_name: "Furnace repair",
    provider_name: "Mike Patterson",
    start_time: new Date(Date.now() - 172800000).toISOString(),
    end_time: new Date(Date.now() - 172800000 + 5400000).toISOString(),
    created_at: new Date(Date.now() - 259200000).toISOString(),
    status: "completed",
    sync_status: "synced",
    external_system: "native",
  },
];

async function getBookings(): Promise<{
  bookings: Partial<Booking>[];
  live: boolean;
}> {
  try {
    const bookings = await serverApi().listBookings(false);
    return { bookings, live: true };
  } catch {
    return { bookings: demoBookings, live: false };
  }
}

function formatDatePart(date: Date) {
  return date.toLocaleDateString(undefined, {
    weekday: "short",
    month: "short",
    day: "numeric",
  });
}

function formatTimePart(date: Date) {
  return date.toLocaleTimeString(undefined, {
    hour: "numeric",
    minute: "2-digit",
  });
}

function renderRange(start?: string, end?: string) {
  if (!start || !end) return "—";
  const s = new Date(start);
  const e = new Date(end);
  return (
    <span className="inline-flex flex-wrap gap-x-1.5 gap-y-0.5">
      <span className="whitespace-nowrap">{formatDatePart(s)},</span>
      <span className="whitespace-nowrap">
        {formatTimePart(s)}–{formatTimePart(e)}
      </span>
    </span>
  );
}

function renderCreated(iso?: string) {
  if (!iso) return "—";
  const date = new Date(iso);
  return (
    <span className="inline-flex flex-wrap gap-x-1.5 gap-y-0.5">
      <span className="whitespace-nowrap">{formatDatePart(date)},</span>
      <span className="whitespace-nowrap">{formatTimePart(date)}</span>
    </span>
  );
}

export default async function BookingsPage({
  searchParams,
}: {
  searchParams?: Promise<{ view?: string }>;
}) {
  const params = await searchParams;
  const activeView = params?.view === "past" ? "past" : "upcoming";
  const { bookings: allBookings, live } = await getBookings();
  const now = Date.now();
  const upcomingBookings = allBookings
    .filter((booking) => !booking.end_time || new Date(booking.end_time).getTime() >= now)
    .sort(
      (a, b) =>
        new Date(a.start_time ?? 0).getTime() - new Date(b.start_time ?? 0).getTime()
    );
  const pastBookings = allBookings
    .filter((booking) => booking.end_time && new Date(booking.end_time).getTime() < now)
    .sort(
      (a, b) =>
        new Date(b.start_time ?? 0).getTime() - new Date(a.start_time ?? 0).getTime()
    );
  const bookings = activeView === "past" ? pastBookings : upcomingBookings;

  return (
    <div>
      <PageHeader
        title="Bookings"
        description="Appointments and sync state with the calendar of record."
      />

      {!live ? (
        <div className="mb-4 rounded-md border border-amber-200 bg-amber-50 px-4 py-2 text-xs text-amber-700">
          Showing demo data — start the API to see real bookings.
        </div>
      ) : null}

      <Card>
        <CardHeader>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h2 className="text-sm font-semibold text-slate-900">
              {activeView === "past" ? "Past" : "Upcoming"} ({bookings.length})
            </h2>
            <div className="inline-flex rounded-md border border-slate-200 bg-slate-50 p-1 text-sm">
              <Link
                href="/bookings?view=upcoming"
                className={`rounded px-3 py-1 font-medium ${
                  activeView === "upcoming"
                    ? "bg-white text-slate-900 shadow-sm"
                    : "text-slate-500 hover:text-slate-800"
                }`}
              >
                Upcoming
              </Link>
              <Link
                href="/bookings?view=past"
                className={`rounded px-3 py-1 font-medium ${
                  activeView === "past"
                    ? "bg-white text-slate-900 shadow-sm"
                    : "text-slate-500 hover:text-slate-800"
                }`}
              >
                Past
              </Link>
            </div>
          </div>
        </CardHeader>
        <CardContent className="p-0">
          <div className="overflow-x-auto">
          <table className="w-full min-w-[1180px] text-sm">
            <thead className="bg-slate-50 text-left text-xs uppercase tracking-wide text-slate-500">
              <tr>
                <th className="px-5 py-3 font-medium">ID</th>
                <th className="px-5 py-3 font-medium">Customer</th>
                <th className="px-5 py-3 font-medium">Address</th>
                <th className="px-5 py-3 font-medium">Service</th>
                <th className="px-5 py-3 font-medium">Provider</th>
                <th className="px-5 py-3 font-medium">Lead ID</th>
                <th className="w-60 px-5 py-3 font-medium">When</th>
                <th className="px-5 py-3 font-medium">Created</th>
                <th className="px-5 py-3 font-medium">Status</th>
                <th className="px-5 py-3 font-medium">Sync</th>
                <th className="px-5 py-3 font-medium">System</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {bookings.length === 0 ? (
                <tr>
                  <td colSpan={11} className="px-5 py-8 text-center text-sm text-slate-400">
                    No {activeView} bookings.
                  </td>
                </tr>
              ) : bookings.map((b) => (
                <tr
                  key={b.id}
                  id={b.id ? `booking-${b.id}` : undefined}
                  className="scroll-mt-24 hover:bg-slate-50 target:bg-blue-50"
                >
                  <td className="px-5 py-3 font-mono text-xs text-slate-500">
                    {b.id && live ? (
                      <Link
                        href={`/bookings#booking-${b.id}`}
                        className="underline underline-offset-2 hover:text-slate-800"
                      >
                        {String(b.id).slice(0, 8)}
                      </Link>
                    ) : (
                      String(b.id).slice(0, 8)
                    )}
                  </td>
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
                    {renderRange(b.start_time, b.end_time)}
                  </td>
                  <td className="px-5 py-3 text-slate-600">
                    {renderCreated(b.created_at)}
                  </td>
                  <td className="px-5 py-3">
                    <span className="rounded-full bg-blue-50 px-2 py-0.5 text-[10px] font-semibold uppercase text-blue-700">
                      {b.status}
                    </span>
                  </td>
                  <td className="px-5 py-3">
                    {!b.external_system || b.external_system === "native" ? (
                      <span className="text-xs text-slate-400">—</span>
                    ) : (
                      <span
                        className={`rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase ${
                          b.sync_status === "synced"
                            ? "bg-emerald-50 text-emerald-700"
                            : b.sync_status === "error"
                            ? "bg-rose-50 text-rose-700"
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
                </tr>
              ))}
            </tbody>
          </table>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
