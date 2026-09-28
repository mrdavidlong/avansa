import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page-header";
import { type Booking, type Conversation } from "@/lib/api";
import { serverApi } from "@/lib/server-api";
import Link from "next/link";
import { BookingsTable } from "./bookings-table";
import { requireAuth } from "@/lib/require-auth";

async function getBookings(): Promise<{
  bookings: Partial<Booking>[];
  conversations: Partial<Conversation>[];
}> {
  try {
    const sapi = await serverApi();
    // Conversations are fetched unfiltered (not just escalation_status:
    // needs_review) so the Needs Human toggle can flip a booking's state in
    // either direction, not just off.
    const [bookings, conversations] = await Promise.all([
      sapi.listBookings(false),
      sapi.listConversations(),
    ]);
    return { bookings, conversations };
  } catch (err) {
    // Surface real failures in Vercel runtime logs instead of masking with
    // demo data. Empty result + visible log line is much clearer than
    // hardcoded fake rows that look like a working dashboard.
    console.error("[bookings/page] failed to load bookings:", err);
    return { bookings: [], conversations: [] };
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
  const { bookings: allBookings, conversations } = await getBookings();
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
            <BookingsTable
              bookings={bookings}
              conversations={conversations}
              live={true}
              activeView={activeView}
            />
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
