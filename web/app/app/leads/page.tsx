import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page-header";
import { type Booking, type Conversation, type Lead } from "@/lib/api";
import { serverApi } from "@/lib/server-api";
import { CONTACT_STAGE_ORDER } from "../contacts/contact-format";
import { StageKey } from "../contacts/stage-key";

// Every stage a lead can show: a lead always asked for service, so never Contacted.
const LEAD_PAGE_STAGES = CONTACT_STAGE_ORDER.filter((stage) => stage !== "contacted");
import { LeadsTable } from "./leads-table";
import { requireAuth } from "@/lib/require-auth";

async function getLeads(): Promise<{
  leads: Partial<Lead>[];
  bookings: Partial<Booking>[];
  conversations: Partial<Conversation>[];
  tz: string | null;
}> {
  try {
    const sapi = await serverApi();
    // Load business once per page render so the table can render every
    // timestamp in the owner's local time. See bookings/[id]/page.tsx for
    // the underlying timezone-on-Vercel-is-UTC bug this prevents.
    // Conversations are fetched unfiltered (not just escalation_status:
    // needs_review) so the Needs Human toggle can flip a lead's state in
    // either direction, not just off.
    const [leads, bookings, conversations, business] = await Promise.all([
      sapi.listLeads(),
      sapi.listBookings(false),
      sapi.listConversations(),
      sapi.getBusiness().catch(() => null),
    ]);
    return { leads, bookings, conversations, tz: business?.timezone ?? null };
  } catch (err) {
    // Surface real failures in Vercel runtime logs instead of masking with
    // demo data. Empty result + visible log line is much clearer than
    // hardcoded fake rows that look like a working dashboard.
    console.error("[leads/page] failed to load leads:", err);
    return { leads: [], bookings: [], conversations: [], tz: null };
  }
}

export default async function LeadsPage() {
  requireAuth();
  const { leads, bookings, conversations, tz } = await getLeads();

  return (
    <div>
      <PageHeader
        title="Leads"
        description="Every request your front office took, and how far it got."
      />

      <Card>
        <CardHeader>
          <h2 className="text-sm font-semibold text-slate-900">
            All leads ({leads.length})
          </h2>
          <StageKey stages={LEAD_PAGE_STAGES} />
        </CardHeader>
        <CardContent className="p-0">
          <div className="overflow-x-auto">
            <LeadsTable
              leads={leads}
              bookings={bookings}
              conversations={conversations}
              live={true}
              tz={tz}
            />
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
