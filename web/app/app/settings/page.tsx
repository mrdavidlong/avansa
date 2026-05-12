import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page-header";

const agents = [
  {
    name: "Concierge Agent",
    icon: "💬",
    goal: "Answer inbound questions and capture intake.",
    channels: "Web chat, phone, SMS",
  },
  {
    name: "Qualification Agent",
    icon: "✅",
    goal: "Turn conversations into structured lead records.",
    channels: "All inbound channels",
  },
  {
    name: "Booking Agent",
    icon: "📅",
    goal: "Find valid slots and create bookings.",
    channels: "Calendar, SMS, web chat",
  },
  {
    name: "Follow-up Agent",
    icon: "✉️",
    goal: "Send reminders, missed-call recovery, review requests.",
    channels: "SMS, email",
  },
];

const knowledgeSources = [
  { name: "Pricing sheet — 2026", status: "Indexed" },
  { name: "Service area & dispatch rules", status: "Pending" },
  { name: "Cancellation policy", status: "Indexed" },
];

export default function SettingsPage() {
  return (
    <div>
      <PageHeader
        title="Settings"
        description="Business profile, channels, integrations, agents, and knowledge."
      />

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <h2 className="text-base font-semibold text-slate-900">
              Business profile
            </h2>
          </CardHeader>
          <CardContent>
            <dl className="space-y-3 text-sm">
              <Row label="Name" value="Mike's HVAC" />
              <Row label="Vertical" value="Home services" />
              <Row label="Service area" value="Bellevue, Seattle, Kirkland, Redmond" />
              <Row label="Main phone" value="(425) 555-0100" />
              <Row label="Plan" value="Standard — $399/mo" />
            </dl>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <h2 className="text-base font-semibold text-slate-900">
              Connected channels
            </h2>
          </CardHeader>
          <CardContent>
            <dl className="space-y-3 text-sm">
              <Row label="Web chat" value="Connected" />
              <Row label="Phone (Vapi)" value="Connected" />
              <Row label="SMS (Twilio)" value="Connected" />
              <Row label="Google Calendar" value="Connected" />
            </dl>
          </CardContent>
        </Card>
      </div>

      <div className="mt-6">
        <Card>
          <CardHeader>
            <h2 className="text-base font-semibold text-slate-900">Agents</h2>
            <p className="text-sm text-slate-500">
              The four built-in agents that run your front office.
            </p>
          </CardHeader>
          <CardContent>
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
              {agents.map((a) => (
                <div
                  key={a.name}
                  className="rounded-md border border-slate-200 p-4"
                >
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-2">
                      <span className="text-xl">{a.icon}</span>
                      <div className="text-sm font-semibold text-slate-900">
                        {a.name}
                      </div>
                    </div>
                    <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-[10px] font-semibold uppercase text-emerald-700">
                      Enabled
                    </span>
                  </div>
                  <p className="mt-2 text-sm text-slate-600">{a.goal}</p>
                  <p className="mt-1 text-xs text-slate-400">{a.channels}</p>
                </div>
              ))}
            </div>
          </CardContent>
        </Card>
      </div>

      <div className="mt-6">
        <Card>
          <CardHeader>
            <h2 className="text-base font-semibold text-slate-900">
              Knowledge sources
            </h2>
            <p className="text-sm text-slate-500">
              Shared business knowledge — used by all agents via RAG.
            </p>
          </CardHeader>
          <CardContent className="p-0">
            <ul className="divide-y divide-slate-100">
              {knowledgeSources.map((k) => (
                <li
                  key={k.name}
                  className="flex items-center justify-between px-5 py-3 text-sm"
                >
                  <span className="text-slate-700">{k.name}</span>
                  <span
                    className={`rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase ${
                      k.status === "Indexed"
                        ? "bg-emerald-50 text-emerald-700"
                        : "bg-amber-50 text-amber-700"
                    }`}
                  >
                    {k.status}
                  </span>
                </li>
              ))}
            </ul>
          </CardContent>
        </Card>
      </div>
    </div>
  );
}

function Row({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-center justify-between border-b border-slate-100 pb-2 last:border-b-0 last:pb-0">
      <dt className="text-slate-500">{label}</dt>
      <dd className="font-medium text-slate-900">{value}</dd>
    </div>
  );
}
