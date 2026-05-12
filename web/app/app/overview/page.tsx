import { Card, CardHeader, CardTitle, CardValue, CardContent } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page-header";

// TODO: replace these with live data from /api/v1/* once the dashboard is
// wired to the seed business. For now the page renders deterministic numbers
// so we can ship the skeleton today.
const kpis = [
  { label: "Recovered leads", value: "14", note: "+9 this week" },
  { label: "Bookings today", value: "6", note: "3 from missed-call recovery" },
  { label: "First-response time", value: "8s", note: "median" },
  { label: "Follow-ups due", value: "11", note: "4 overdue" },
];

const recentActivity = [
  { time: "just now", text: "Booked: Sarah Chen — AC tune-up, Thu 2:00 PM" },
  { time: "3 min ago", text: "New lead: Mike Rodriguez — Drain cleaning" },
  { time: "7 min ago", text: "Recovered: Jen Park — Missed call → SMS reply" },
  { time: "12 min ago", text: "Booked: Tom Hayes — Furnace inspection, Fri 10:00 AM" },
];

export default function OverviewPage() {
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
              {recentActivity.map((a, i) => (
                <li
                  key={i}
                  className="flex items-center justify-between py-3 text-sm"
                >
                  <span className="text-slate-700">{a.text}</span>
                  <span className="text-xs text-slate-400">{a.time}</span>
                </li>
              ))}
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
            <ul className="space-y-3 text-sm">
              <li className="flex items-center justify-between">
                <span className="text-slate-700">
                  3 missed-call leads asked for same-day service
                </span>
                <span className="rounded-full bg-amber-50 px-2 py-0.5 text-xs font-medium text-amber-700">
                  Urgent
                </span>
              </li>
              <li className="flex items-center justify-between">
                <span className="text-slate-700">
                  4 overdue follow-ups from yesterday's qualified leads
                </span>
                <span className="rounded-full bg-rose-50 px-2 py-0.5 text-xs font-medium text-rose-700">
                  Overdue
                </span>
              </li>
              <li className="flex items-center justify-between">
                <span className="text-slate-700">
                  1 booking failed to sync to Google Calendar
                </span>
                <span className="rounded-full bg-amber-50 px-2 py-0.5 text-xs font-medium text-amber-700">
                  Review
                </span>
              </li>
            </ul>
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
