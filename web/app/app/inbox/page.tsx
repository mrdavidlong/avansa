import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page-header";

const conversations = [
  {
    id: "CNV-88321",
    title: "Website chat · Lead LD-1048",
    channel: "Chat",
    preview: "Customer wants a deep cleaning next week.",
    when: "9:41 AM",
    badge: "Answered",
    badgeClass: "bg-blue-50 text-blue-700",
  },
  {
    id: "CNV-88322",
    title: "Phone · Missed call from (425) 555-0199",
    channel: "Phone",
    preview: "Missed-call recovery SMS sent.",
    when: "9:02 AM",
    badge: "Missed call",
    badgeClass: "bg-amber-50 text-amber-700",
  },
  {
    id: "CNV-88323",
    title: "SMS · Customer C-2081",
    channel: "SMS",
    preview: "Repeat customer confirmed recurring service.",
    when: "8:45 AM",
    badge: "Booked",
    badgeClass: "bg-emerald-50 text-emerald-700",
  },
];

export default function InboxPage() {
  return (
    <div>
      <PageHeader
        title="Inbox"
        description="Customer conversations across chat, phone, missed calls, and SMS."
      />

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-[360px_1fr]">
        <Card className="overflow-hidden">
          <CardHeader>
            <h2 className="text-sm font-semibold text-slate-900">
              Conversations
            </h2>
          </CardHeader>
          <div className="border-t border-slate-100">
            {conversations.map((c) => (
              <button
                key={c.id}
                className="w-full border-b border-slate-100 px-5 py-4 text-left last:border-b-0 hover:bg-slate-50"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="text-sm font-medium text-slate-900">
                    {c.title}
                  </div>
                  <span
                    className={`whitespace-nowrap rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${c.badgeClass}`}
                  >
                    {c.badge}
                  </span>
                </div>
                <div className="mt-1 text-xs text-slate-500">{c.preview}</div>
                <div className="mt-1 text-xs text-slate-400">
                  {c.channel} · {c.when}
                </div>
              </button>
            ))}
          </div>
        </Card>

        <Card>
          <CardHeader>
            <h2 className="text-base font-semibold text-slate-900">
              Select a conversation
            </h2>
          </CardHeader>
          <CardContent>
            <p className="text-sm text-slate-500">
              The detail pane will show the full transcript, customer context,
              and quick actions (reply, takeover, create lead) once we wire up
              real data.
            </p>
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
