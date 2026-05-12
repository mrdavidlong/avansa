import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page-header";

const followups = [
  {
    id: "FU-401",
    trigger: "Missed-call recovery",
    channel: "SMS",
    due: "Today 11:00 AM",
    status: "Due today",
    statusClass: "bg-amber-50 text-amber-700",
  },
  {
    id: "FU-402",
    trigger: "Quote follow-up",
    channel: "SMS",
    due: "Yesterday 4:00 PM",
    status: "Overdue",
    statusClass: "bg-rose-50 text-rose-700",
  },
  {
    id: "FU-403",
    trigger: "Appointment reminder",
    channel: "SMS",
    due: "Tomorrow 10:00 AM",
    status: "Scheduled",
    statusClass: "bg-blue-50 text-blue-700",
  },
];

export default function FollowupsPage() {
  return (
    <div>
      <PageHeader
        title="Follow-ups"
        description="Due, overdue, and scheduled outreach across SMS, email, and call-backs."
      />

      <Card>
        <CardHeader>
          <h2 className="text-sm font-semibold text-slate-900">Queue</h2>
        </CardHeader>
        <CardContent className="p-0">
          <table className="w-full text-sm">
            <thead className="bg-slate-50 text-left text-xs uppercase tracking-wide text-slate-500">
              <tr>
                <th className="px-5 py-3 font-medium">ID</th>
                <th className="px-5 py-3 font-medium">Trigger</th>
                <th className="px-5 py-3 font-medium">Channel</th>
                <th className="px-5 py-3 font-medium">Due</th>
                <th className="px-5 py-3 font-medium">Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {followups.map((f) => (
                <tr key={f.id} className="hover:bg-slate-50">
                  <td className="px-5 py-3 font-mono text-xs text-slate-500">
                    {f.id}
                  </td>
                  <td className="px-5 py-3 text-slate-700">{f.trigger}</td>
                  <td className="px-5 py-3 text-slate-600">{f.channel}</td>
                  <td className="px-5 py-3 text-slate-700">{f.due}</td>
                  <td className="px-5 py-3">
                    <span
                      className={`rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase ${f.statusClass}`}
                    >
                      {f.status}
                    </span>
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
