import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page-header";
import { type Booking } from "@/lib/api";
import { serverApi } from "@/lib/server-api";
import Link from "next/link";
import { BookingsTable } from "./bookings-table";
import { requireAuth } from "@/lib/require-auth";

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
    const bookings = await (await serverApi()).listBookings(false);
    return { bookings, live: true };
  } catch {
    return { bookings: demoBookings, live: false };
  }
}


export default async function BookingsPage({
  searchParams,
}: {
  searchParams?: Promise<{ view?: string }>;
}) {
  requireAuth();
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
            <BookingsTable bookings={bookings} live={live} activeView={activeView} />
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
