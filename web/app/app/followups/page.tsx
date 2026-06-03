import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page-header";
import { type Followup } from "@/lib/api";
import { serverApi } from "@/lib/server-api";
import { requireAuth } from "@/lib/require-auth";

export const dynamic = "force-dynamic";

async function getFollowups(): Promise<{
  followups: Partial<Followup>[];
  tz: string | null;
}> {
  try {
    const sapi = await serverApi();
    // Load business once so Due-column timestamps render in the business's
    // local time (the Server Component runs in UTC on Vercel; without an
    // explicit timeZone option toLocaleString would show every due-at 7-8
    // hours off for a Pacific business).
    const [followups, business] = await Promise.all([
      sapi.listFollowups(),
      sapi.getBusiness().catch(() => null),
    ]);
    return { followups, tz: business?.timezone ?? null };
  } catch (err) {
    // Surface real failures in Vercel runtime logs instead of masking with
    // demo data. Empty result + visible log line is much clearer than
    // hardcoded fake rows that look like a working dashboard.
    console.error("[followups/page] failed to load followups:", err);
    return { followups: [], tz: null };
  }
}

function formatTrigger(trigger?: string) {
  if (!trigger) return "—";
  return trigger
    .split("_")
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
    .join(" ");
}

function formatDatePart(date: Date, tz: string | null) {
  return date.toLocaleDateString(undefined, {
    weekday: "short",
    month: "short",
    day: "numeric",
    timeZone: tz ?? "UTC",
  });
}

function formatTimePart(date: Date, tz: string | null) {
  return date.toLocaleTimeString(undefined, {
    hour: "numeric",
    minute: "2-digit",
    timeZone: tz ?? "UTC",
  });
}

function renderDue(iso: string | undefined, tz: string | null) {
  if (!iso) return "—";
  const date = new Date(iso);
  return (
    <span className="inline-flex flex-wrap gap-x-1.5 gap-y-0.5">
      <span className="whitespace-nowrap">{formatDatePart(date, tz)},</span>
      <span className="whitespace-nowrap">{formatTimePart(date, tz)}</span>
    </span>
  );
}

function shortId(id?: string) {
  if (!id) return "—";
  return id.length > 12 ? `${id.slice(0, 4)}…${id.slice(-4)}` : id;
}

function followupStatus(followup: Partial<Followup>) {
  if (followup.status === "pending" && followup.due_at && new Date(followup.due_at) < new Date()) {
    return {
      label: "Overdue",
      className: "bg-rose-50 text-rose-700",
    };
  }
  if (followup.status === "pending") {
    return {
      label: "Due",
      className: "bg-amber-50 text-amber-700",
    };
  }
  return {
    label: followup.status ?? "—",
    className: "bg-blue-50 text-blue-700",
  };
}

export default async function FollowupsPage() {
  requireAuth();
  const { followups, tz } = await getFollowups();
  const overdueCount = followups.filter(
    (f) => f.status === "pending" && f.due_at && new Date(f.due_at) < new Date()
  ).length;

  return (
    <div>
      <PageHeader
        title="Follow-ups"
        description="Due, overdue, and scheduled outreach across SMS, email, and call-backs."
      />

      <Card>
        <CardHeader>
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-slate-900">Follow-up list</h2>
            {overdueCount > 0 && (
              <span className="rounded-full bg-rose-50 px-2 py-0.5 text-xs font-semibold text-rose-700">
                {overdueCount} overdue
              </span>
            )}
          </div>
        </CardHeader>
        <CardContent className="p-0">
          <div className="overflow-x-auto">
          <table className="w-full min-w-[640px] text-sm">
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
                    {shortId(String(f.id))}
                  </td>
                  <td className="px-5 py-3 text-slate-700">
                    {formatTrigger(f.trigger_type)}
                  </td>
                  <td className="px-5 py-3 text-slate-600 uppercase">
                    {f.channel ?? "—"}
                  </td>
                  <td className="px-5 py-3 text-slate-700">
                    {renderDue(f.due_at, tz)}
                  </td>
                  <td className="px-5 py-3">
                    <span
                      className={`rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase ${followupStatus(f).className}`}
                    >
                      {followupStatus(f).label}
                    </span>
                  </td>
                </tr>
              ))}
              {followups.length === 0 && (
                <tr>
                  <td colSpan={5} className="px-5 py-8 text-center text-sm text-slate-400">
                    No follow-ups yet.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
          </div>
        </CardContent>
      </Card>

      <Card className="mt-6">
        <CardHeader>
          <h2 className="text-sm font-semibold text-slate-900">How follow-ups work</h2>
        </CardHeader>
        <CardContent className="space-y-5 text-xs text-slate-600">
          <div>
            <p className="mb-2 font-medium text-slate-700">What are follow-ups?</p>
            <p>
              Follow-ups are proactive SMS messages Avansa sends on your behalf. They are created
              automatically by system events (a missed call, an unbooked lead, an upcoming
              appointment) and fire at the scheduled time unless you dismiss them first.
            </p>
          </div>

          <div>
            <p className="mb-2 font-medium text-slate-700">Types &amp; due date calculation</p>
            <table className="w-full border-separate border-spacing-y-1">
              <thead>
                <tr className="text-left text-slate-500">
                  <th className="pr-4 font-medium">Type</th>
                  <th className="pr-4 font-medium">Trigger</th>
                  <th className="font-medium">Due date</th>
                </tr>
              </thead>
              <tbody className="align-top">
                <tr>
                  <td className="pr-4 font-mono">Missed Call Recovery</td>
                  <td className="pr-4">Owner's line goes unanswered</td>
                  <td>Call time + 60 seconds</td>
                </tr>
                <tr>
                  <td className="pr-4 font-mono">Quote Followup</td>
                  <td className="pr-4">Lead created, no booking made (3-step sequence)</td>
                  <td>+24 h, +72 h, +7 days from lead created</td>
                </tr>
                <tr>
                  <td className="pr-4 font-mono">Appointment Reminder</td>
                  <td className="pr-4">Booking created in scheduled state</td>
                  <td>Booking start − 24 hours</td>
                </tr>
                <tr>
                  <td className="pr-4 font-mono">Review Request</td>
                  <td className="pr-4">Booking moves to completed</td>
                  <td>Booking end + 24 hours</td>
                </tr>
              </tbody>
            </table>
          </div>

          <div>
            <p className="mb-2 font-medium text-slate-700">Status lifecycle</p>
            <div className="space-y-1 font-mono">
              <p><span className="text-amber-600">pending</span> → <span className="text-emerald-600">sent</span> &nbsp;&nbsp; auto-sent by worker at due date</p>
              <p><span className="text-amber-600">pending</span> → <span className="text-slate-500">dismissed</span> &nbsp;&nbsp; you dismiss it, lead books, or customer replies "stop"</p>
              <p><span className="text-amber-600">pending</span> → <span className="text-rose-600">failed</span> &nbsp;&nbsp; SMS delivery error</p>
            </div>
            <p className="mt-2">
              The queue auto-clears when a lead books — all remaining steps in a{" "}
              <span className="font-mono">quote_followup</span> sequence are dismissed automatically.
            </p>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
