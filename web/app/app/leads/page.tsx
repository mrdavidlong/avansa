import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page-header";
import { type Booking, type Lead } from "@/lib/api";
import { serverApi } from "@/lib/server-api";
import { LeadsTable } from "./leads-table";
import { requireAuth } from "@/lib/require-auth";

async function getLeads(): Promise<{
  leads: Partial<Lead>[];
  bookings: Partial<Booking>[];
  tz: string | null;
}> {
  try {
    const sapi = await serverApi();
    // Load business once per page render so the table can render every
    // timestamp in the owner's local time. See bookings/[id]/page.tsx for
    // the underlying timezone-on-Vercel-is-UTC bug this prevents.
    const [leads, bookings, business] = await Promise.all([
      sapi.listLeads(),
      sapi.listBookings(false),
      sapi.getBusiness().catch(() => null),
    ]);
    return { leads, bookings, tz: business?.timezone ?? null };
  } catch (err) {
    // Surface real failures in Vercel runtime logs instead of masking with
    // demo data. Empty result + visible log line is much clearer than
    // hardcoded fake rows that look like a working dashboard.
    console.error("[leads/page] failed to load leads:", err);
    return { leads: [], bookings: [], tz: null };
  }
}

export default async function LeadsPage() {
  requireAuth();
  const { leads, bookings, tz } = await getLeads();

  return (
    <div>
      <PageHeader
        title="Leads"
        description="Inbound opportunities with qualification status."
      />

      <Card>
        <CardHeader>
          <h2 className="text-sm font-semibold text-slate-900">
            All leads ({leads.length})
          </h2>
        </CardHeader>
        <CardContent className="p-0">
          <div className="overflow-x-auto">
            <LeadsTable leads={leads} bookings={bookings} live={true} tz={tz} />
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
