import Link from "next/link";
import { Card, CardHeader, CardTitle, CardValue, CardContent } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page-header";
import { type OverviewData } from "@/lib/api";
import { serverApi } from "@/lib/server-api";
import { requireAuth } from "@/lib/require-auth";

function formatRelativeTime(iso: string): string {
  const diff = Date.now() - new Date(iso).getTime();
  const mins = Math.floor(diff / 60000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins} min ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs}h ago`;
  return `${Math.floor(hrs / 24)}d ago`;
}

function formatDollars(amount: number): string {
  if (amount >= 1000) return `$${(amount / 1000).toFixed(1)}k`;
  return `$${amount.toLocaleString()}`;
}

export default async function OverviewPage() {
  requireAuth();
  let data: OverviewData | null = null;
  try {
    data = await (await serverApi()).getOverview();
  } catch {
    // API unavailable — page renders with placeholder dashes
  }

  const kpis: {
    label: string;
    tooltip: string;
    value: string;
    notes: { text: string; className: string }[];
    href: "/leads" | "/bookings";
  }[] = [
    {
      label: "Total Leads",
      tooltip: "All leads ever created from any channel (web chat, AI phone, missed-call SMS).",
      value: data ? String(data.total_leads) : "—",
      notes: [
        { text: data ? `+${data.leads_last_30d} last 30 days` : "", className: "text-emerald-600" },
        { text: data ? `${data.jobs_completed_30d} jobs completed last 30 days` : "", className: "text-slate-500" },
      ],
      href: "/leads",
    },
    {
      label: "Total Bookings",
      tooltip: "All bookings ever created. Sub-lines show last 30 days, upcoming scheduled appointments, and today's appointments.",
      value: data ? String(data.bookings_total) : "—",
      notes: [
        { text: data ? `${data.bookings_last_30d} last 30 days` : "", className: "text-slate-500" },
        { text: data ? `${data.bookings_future} upcoming` : "", className: "text-emerald-600" },
        { text: data ? `${data.bookings_today} today` : "", className: "text-emerald-600" },
      ],
      href: "/bookings",
    },
    {
      label: "Revenue Recovered",
      tooltip: "Estimated revenue from AI-recovered leads (missed calls + AI voice calls) × $450 avg ticket. Shows all-time total; sub-line shows the last 30 days.",
      value: data ? formatDollars(data.recovered_revenue_total) : "—",
      notes: [{ text: data ? `+${formatDollars(data.recovered_revenue_30d)} last 30 days` : "", className: "text-emerald-600" }],
      href: "/leads",
    },
  ];

  const attentionItems = data
    ? [
        data.followups_overdue > 0 && {
          text: `${data.followups_overdue} overdue follow-up${data.followups_overdue !== 1 ? "s" : ""} — send or dismiss`,
          badge: "Overdue",
          color: "rose",
          href: "/followups" as const,
        },
        data.quotes_waiting > 0 && {
          text: `${data.quotes_waiting} quote${data.quotes_waiting !== 1 ? "s" : ""} waiting 2+ days for an answer — worth a follow-up call`,
          badge: "Follow up",
          color: "amber",
          href: "/contacts?quotes=waiting" as const,
        },
        data.sync_errors > 0 && {
          text: `${data.sync_errors} booking${data.sync_errors !== 1 ? "s" : ""} failed to sync to Google Calendar`,
          badge: "Review",
          color: "amber",
          href: "/bookings" as const,
        },
        data.bookings_from_recovery_today > 0 && {
          text: `${data.bookings_from_recovery_today} missed-call lead${data.bookings_from_recovery_today !== 1 ? "s" : ""} converted to bookings today`,
          badge: "Win",
          color: "emerald",
          href: "/leads" as const,
        },
      ].filter(Boolean)
    : [];

  return (
    <div>
      <PageHeader
        title="Overview"
        description="Today's performance, booking activity, and what needs attention."
      />

      <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
        {kpis.map((kpi) => (
          <Link key={kpi.label} href={kpi.href} className="group h-full">
            <Card className="h-full transition hover:ring-2 hover:ring-slate-200">
              <CardHeader className="min-h-[116px]">
                <CardTitle>
                  <span>{kpi.label}</span>
                  <span
                    title={kpi.tooltip}
                    className="ml-1.5 inline-flex h-4 w-4 cursor-help items-center justify-center rounded-full bg-slate-100 text-[10px] font-semibold text-slate-500 hover:bg-slate-200"
                  >
                    ?
                  </span>
                </CardTitle>
                <CardValue>{kpi.value}</CardValue>
                <div className="space-y-0.5">
                  {kpi.notes.filter(n => n.text).map((n, i) => (
                    <div key={i} className={`text-xs font-medium ${n.className}`}>{n.text}</div>
                  ))}
                </div>
              </CardHeader>
            </Card>
          </Link>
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
                data.recent_activity.map((a, i) => {
                  // eslint-disable-next-line @typescript-eslint/no-explicit-any
                  const href = a.lead_id ? (`/leads/${a.lead_id}` as any) : undefined;
                  const stageBadge = a.lead_stage
                    ? {
                        new: "bg-slate-100 text-slate-500",
                        qualified: "bg-indigo-50 text-indigo-600",
                        booked: "bg-emerald-50 text-emerald-700",
                      }[a.lead_stage] ?? "bg-slate-100 text-slate-500"
                    : null;
                  const inner = (
                    <span className="flex items-center justify-between py-3 text-sm">
                      <span className="flex items-center gap-2 text-slate-700">
                        {a.text}
                        {stageBadge && (
                          <span className={`rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase ${stageBadge}`}>
                            {a.lead_stage}
                          </span>
                        )}
                      </span>
                      <span className="ml-4 shrink-0 text-xs text-slate-400">
                        {formatRelativeTime(a.occurred_at)}
                      </span>
                    </span>
                  );
                  return href ? (
                    <li key={i} className="hover:bg-slate-50">
                      <Link href={href} className="block">
                        {inner}
                      </Link>
                    </li>
                  ) : (
                    <li key={i}>{inner}</li>
                  );
                })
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
                    <li key={i}>
                      <Link
                        href={item.href}
                        className="flex items-center justify-between rounded-md px-1 py-1 hover:bg-slate-50"
                      >
                        <span className="text-slate-700">{item.text}</span>
                        <span
                          className={`ml-3 shrink-0 rounded-full px-2 py-0.5 text-xs font-medium ${colorMap[item.color] ?? "bg-slate-100 text-slate-600"}`}
                        >
                          {item.badge}
                        </span>
                      </Link>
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
