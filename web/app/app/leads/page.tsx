import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page-header";
import { api, type Lead } from "@/lib/api";

const stageBadgeClass: Record<string, string> = {
  new: "bg-slate-100 text-slate-700",
  qualified: "bg-emerald-50 text-emerald-700",
  booked: "bg-blue-50 text-blue-700",
  closed_won: "bg-emerald-50 text-emerald-700",
  closed_lost: "bg-slate-100 text-slate-500",
};

// Demo data shown when the API isn't reachable yet (i.e. local dev without
// the backend running).
const demoLeads: Partial<Lead>[] = [
  {
    id: "demo-1",
    stage: "qualified",
    source: "vapi_inbound",
    score: 86,
    intake_json: { service: "AC tune-up", location: "Bellevue" },
  },
  {
    id: "demo-2",
    stage: "new",
    source: "web_chat",
    score: 72,
    intake_json: { service: "Furnace repair", location: "Seattle" },
  },
  {
    id: "demo-3",
    stage: "booked",
    source: "missed_call_recovery",
    score: 91,
    intake_json: { service: "AC repair", location: "Kirkland" },
  },
];

async function getLeads(): Promise<{ leads: Partial<Lead>[]; live: boolean }> {
  try {
    const leads = await api.listLeads();
    return { leads, live: true };
  } catch {
    return { leads: demoLeads, live: false };
  }
}

export default async function LeadsPage() {
  const { leads, live } = await getLeads();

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
          <table className="w-full text-sm">
            <thead className="bg-slate-50 text-left text-xs uppercase tracking-wide text-slate-500">
              <tr>
                <th className="px-5 py-3 font-medium">ID</th>
                <th className="px-5 py-3 font-medium">Stage</th>
                <th className="px-5 py-3 font-medium">Source</th>
                <th className="px-5 py-3 font-medium">Service</th>
                <th className="px-5 py-3 font-medium">Score</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {leads.map((lead) => (
                <tr key={lead.id} className="hover:bg-slate-50">
                  <td className="px-5 py-3 font-mono text-xs text-slate-500">
                    {String(lead.id).slice(0, 8)}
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
                  <td className="px-5 py-3 text-slate-600">{lead.source}</td>
                  <td className="px-5 py-3 text-slate-700">
                    {(lead.intake_json as { service?: string } | undefined)
                      ?.service ?? "—"}
                  </td>
                  <td className="px-5 py-3 text-slate-700">
                    {lead.score ?? "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </CardContent>
      </Card>
    </div>
  );
}
