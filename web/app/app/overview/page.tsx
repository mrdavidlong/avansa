import { Card, CardHeader, CardTitle, CardValue, CardContent } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page-header";
import { api, type OverviewData } from "@/lib/api";

function formatRelativeTime(iso: string): string {
  const diff = Date.now() - new Date(iso).getTime();
  const mins = Math.floor(diff / 60000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins} min ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs}h ago`;
  return `${Math.floor(hrs / 24)}d ago`;
}

export default async function OverviewPage() {
  let data: OverviewData | null = null;
  try {
    data = await api.getOverview();
  } catch {
    // API unavailable — page renders with placeholder dashes
  }

  const kpis = [
    {
      label: "Recovered leads",
      value: data ? String(data.recovered_leads_total) : "—",
      note: data ? `+${data.recovered_leads_this_week} this week` : "",
    },
    {
      label: "Bookings today",
      value: data ? String(data.bookings_today) : "—",
      note: data && data.bookings_from_recovery_today > 0
        ? `${data.bookings_from_recovery_today} from missed-call recovery`
        : "scheduled today",
    },
    {
      label: "Follow-ups due",
      value: data ? String(data.followups_pending) : "—",
      note: data && data.followups_overdue > 0
        ? `${data.followups_overdue} overdue`
        : "pending",
    },
    {
      label: "Sync errors",
      value: data ? String(data.sync_errors) : "—",
      note: data && data.sync_errors === 0 ? "all clear" : "need review",
    },
  ];

  const attentionItems = data
    ? [
        data.followups_overdue > 0 && {
          text: `${data.followups_overdue} overdue follow-up${data.followups_overdue !== 1 ? "s" : ""} from qualified leads`,
          badge: "Overdue",
          color: "rose",
        },
        data.sync_errors > 0 && {
          text: `${data.sync_errors} booking${data.sync_errors !== 1 ? "s" : ""} failed to sync to Google Calendar`,
          badge: "Review",
          color: "amber",
        },
        data.bookings_from_recovery_today > 0 && {
          text: `${data.bookings_from_recovery_today} missed-call lead${data.bookings_from_recovery_today !== 1 ? "s" : ""} converted to bookings today`,
          badge: "Win",
          color: "emerald",
        },
      ].filter(Boolean)
    : [];

  return (
    <div>
      <PageHeader
        title="Overview"
        description="Today's performance, booking activity, and what needs attention."
      />

      <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-4">
        {kpis.map((kpi) => (
          <Card key={kpi.label}>
            <CardHeader>
              <CardTitle>{kpi.label}</CardTitle>
              <CardValue>{kpi.value}</CardValue>
              <div className="text-xs font-medium text-emerald-600">
                {kpi.note}
              </div>
            </CardHeader>
          </Card>
        ))}
      </div>

      <div className="mt-6 grid grid-cols-1 gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <h2 className="text-base font-semibold text-slate-900">
              Recent activity
            </h2>
          </CardHeader>
          <CardContent>
            <ul className="divide-y divide-slate-100">
              {data && data.recent_activity.length > 0 ? (
                data.recent_activity.map((a, i) => (
                  <li
                    key={i}
                    className="flex items-center justify-between py-3 text-sm"
                  >
                    <span className="text-slate-700">{a.text}</span>
                    <span className="text-xs text-slate-400">
                      {formatRelativeTime(a.occurred_at)}
                    </span>
                  </li>
                ))
              ) : (
                <li className="py-3 text-sm text-slate-400">No recent activity</li>
              )}
            </ul>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <h2 className="text-base font-semibold text-slate-900">
              Needs attention
            </h2>
          </CardHeader>
          <CardContent>
            {attentionItems.length > 0 ? (
              <ul className="space-y-3 text-sm">
                {attentionItems.map((item, i) => {
                  if (!item) return null;
                  const colorMap: Record<string, string> = {
                    rose: "bg-rose-50 text-rose-700",
                    amber: "bg-amber-50 text-amber-700",
                    emerald: "bg-emerald-50 text-emerald-700",
                  };
                  return (
                    <li key={i} className="flex items-center justify-between">
                      <span className="text-slate-700">{item.text}</span>
                      <span
                        className={`rounded-full px-2 py-0.5 text-xs font-medium ${colorMap[item.color] ?? "bg-slate-100 text-slate-600"}`}
                      >
                        {item.badge}
                      </span>
                    </li>
                  );
                })}
              </ul>
            ) : (
              <p className="text-sm text-slate-400">All clear — nothing urgent right now.</p>
            )}
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
