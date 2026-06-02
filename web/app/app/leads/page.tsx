import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page-header";
import { type Booking, type Lead } from "@/lib/api";
import { serverApi } from "@/lib/server-api";
import { LeadsTable } from "./leads-table";
import { requireAuth } from "@/lib/require-auth";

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
    const sapi = await serverApi();
    const [leads, bookings] = await Promise.all([
      sapi.listLeads(),
      sapi.listBookings(false),
    ]);
    return { leads, bookings, live: true };
  } catch (err) {
    // Surface the real error in Vercel runtime logs. The previous swallowed-
    // catch made silent prod fallbacks invisible — if listLeads() throws
    // because of auth/CORS/parse issues we want to know in the logs, not
    // discover later that "Showing demo data" is masking a real problem.
    console.error("[leads/page] falling back to demo data:", err);
    return { leads: demoLeads, bookings: [], live: false };
  }
}

export default async function LeadsPage() {
  requireAuth();
  const { leads, bookings, live } = await getLeads();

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
            <LeadsTable leads={leads} bookings={bookings} live={live} />
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
