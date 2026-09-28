import { redirect } from "next/navigation";
import Link from "next/link";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page-header";
import { type Booking, type Lead, type LeadStage, type ConversationWithMessages } from "@/lib/api";
import { serverApi } from "@/lib/server-api";
import { EscalationToggle } from "@/components/escalation-toggle";
import { TranscriptRefresh } from "./transcript-refresh";
import { requireAuth } from "@/lib/require-auth";

const stageBadgeClass: Record<string, string> = {
  new: "bg-slate-100 text-slate-700",
  qualified: "bg-emerald-50 text-emerald-700",
  booked: "bg-blue-50 text-blue-700",
};

const stageLabels: Record<string, string> = {
  new: "New",
  qualified: "Qualified",
  booked: "Booked",
};

const channelBadgeClass: Record<string, string> = {
  chat: "bg-violet-50 text-violet-700",
  phone: "bg-sky-50 text-sky-700",
  sms: "bg-amber-50 text-amber-700",
};

// All formatters take an explicit business timezone (`tz`). Server Component
// runs in UTC on Vercel, so toLocaleString without a timeZone option renders
// every timestamp 7-8 hours off for a Pacific business.
function formatDate(iso: string, tz: string | null) {
  return new Date(iso).toLocaleString("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit",
    timeZone: tz ?? "UTC",
  });
}

function formatTime(iso: string, tz: string | null) {
  return new Date(iso).toLocaleString("en-US", {
    weekday: "short",
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
    timeZone: tz ?? "UTC",
  });
}

function formatBookingRange(start: string | undefined, end: string | undefined, tz: string | null) {
  if (!start || !end) return "";
  const s = new Date(start);
  const e = new Date(end);
  const day = s.toLocaleDateString("en-US", {
    weekday: "short",
    month: "short",
    day: "numeric",
    timeZone: tz ?? "UTC",
  });
  const time = (d: Date) =>
    d.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit", timeZone: tz ?? "UTC" });
  return `${day} · ${time(s)}–${time(e)}`;
}

function getLeadServiceName(lead: Lead): string {
  const intake = lead.intake_json as { service_type?: string; service?: string } | undefined;
  return lead.service_name ?? intake?.service_type ?? intake?.service ?? "—";
}

export default async function LeadDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  requireAuth();
  const { id } = await params;

  // Close over id for the server action.
  async function updateStage(formData: FormData) {
    "use server";
    const stage = formData.get("stage") as LeadStage;
    await (await serverApi()).updateLead(id, { stage });
    redirect(`/leads/${id}`);
  }

  let lead;
  let conversation: ConversationWithMessages | null = null;
  let bookings: Booking[] = [];
  let tz: string | null = null;

  try {
    const sapi = await serverApi();
    // Load business once per render so every Created/Updated/booking-time
    // field renders in the owner's local time. Without this the Server
    // Component falls back to the runtime's tz (UTC on Vercel) and every
    // timestamp shows 7-8 hours off for a Pacific business.
    const [fetchedLead, conversations, fetchedBookings, business] = await Promise.all([
      sapi.getLead(id),
      sapi.listConversations({ leadId: id }),
      sapi.listBookings(false).catch(() => [] as Booking[]),
      sapi.getBusiness().catch(() => null),
    ]);
    lead = fetchedLead;
    tz = business?.timezone ?? null;
    bookings = fetchedBookings
      .filter((booking) => booking.lead_id === id)
      .sort(
        (a, b) =>
          new Date(b.start_time).getTime() - new Date(a.start_time).getTime()
      );
    if (conversations[0]) {
      conversation = await sapi.getConversation(conversations[0].id);
    }
  } catch {
    return (
      <div>
        <PageHeader
          title="Lead not found"
          description="This lead does not exist or could not be loaded."
          action={
            <Link
              href="/leads"
              className="text-sm text-slate-500 hover:text-slate-800"
            >
              ← All Leads
            </Link>
          }
        />
      </div>
    );
  }

  const intakeEntries = Object.entries(lead.intake_json ?? {});
  // Lead-capture-mode intake fields. Surfaced as a banner at the top so the
  // owner sees the follow-up state without scrolling through raw intake keys.
  const intake = (lead.intake_json ?? {}) as {
    preferred_time?: string;
    requires_booking_followup?: boolean;
    change_request?: boolean;
    change_note?: string;
    cancellation_request?: boolean;
    cancellation_note?: string;
  };
  const needsFollowup = Boolean(intake.requires_booking_followup);
  const followupLabel = intake.cancellation_request
    ? "Cancellation request — needs follow-up"
    : intake.change_request
      ? "Change request — needs follow-up"
      : "New request — needs booking";
  const followupNote = intake.cancellation_note ?? intake.change_note ?? null;
  const primaryBooking = bookings[0];
  const primaryBookingRange = primaryBooking
    ? formatBookingRange(primaryBooking.start_time, primaryBooking.end_time, tz)
    : "";
  const isWaitingForPhoneTranscript =
    conversation?.channel === "phone" && conversation.messages.length === 0;

  return (
    <div className="space-y-6">
      <TranscriptRefresh enabled={isWaitingForPhoneTranscript} />

      <PageHeader
        title={`Lead ${lead.id.slice(0, 8)}`}
        description={`Created ${formatDate(lead.created_at, tz)} · source: ${lead.source ?? "unknown"}`}
        action={
          <Link
            href="/leads"
            className="text-sm text-slate-500 hover:text-slate-800"
          >
            ← All Leads
          </Link>
        }
      />

      {needsFollowup && (
        <div className="rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          <div className="font-semibold">{followupLabel}</div>
          {intake.preferred_time && (
            <div className="mt-1">
              Customer prefers: <span className="font-medium">{intake.preferred_time}</span>
            </div>
          )}
          {followupNote && (
            <div className="mt-1 text-amber-800">Note: {followupNote}</div>
          )}
          <div className="mt-2 text-xs text-amber-700">
            Online booking is off — confirm a time with the customer and create the appointment in your system.
          </div>
        </div>
      )}

      {/* Details + Stage update */}
      <div className="grid grid-cols-3 gap-6">
        {/* Lead details */}
        <div className="col-span-2">
          <Card>
            <CardHeader>
              <h2 className="text-sm font-semibold text-slate-900">
                Lead Details
              </h2>
            </CardHeader>
            <CardContent>
              <dl className="divide-y divide-slate-100 text-sm">
                <div className="flex items-center justify-between py-2">
                  <dt className="text-slate-500">Stage</dt>
                  <dd>
                    <span
                      className={`rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase ${stageBadgeClass[lead.stage] ?? ""}`}
                    >
                      {lead.stage}
                    </span>
                  </dd>
                </div>
                <div className="flex items-center justify-between py-2">
                  <dt className="text-slate-500">Needs Human</dt>
                  <dd>
                    <EscalationToggle
                      conversationId={conversation?.id ?? null}
                      status={conversation?.escalation_status}
                      trigger={conversation?.escalation_trigger}
                      reason={conversation?.escalation_reason}
                    />
                  </dd>
                </div>
                {lead.customer && (
                  <>
                    <div className="flex items-center justify-between py-2">
                      <dt className="text-slate-500">Customer</dt>
                      <dd className="text-slate-800 font-medium">
                        {lead.customer.name ?? "—"}
                      </dd>
                    </div>
                    <div className="flex items-center justify-between py-2">
                      <dt className="text-slate-500">Phone</dt>
                      <dd className="text-slate-700">{lead.customer.phone ?? "—"}</dd>
                    </div>
                    <div className="flex items-center justify-between py-2">
                      <dt className="text-slate-500">Address</dt>
                      <dd className="text-slate-700 text-right max-w-[60%]">
                        {lead.customer.address ?? "—"}
                      </dd>
                    </div>
                  </>
                )}
                <div className="flex items-center justify-between py-2">
                  <dt className="text-slate-500">Score</dt>
                  <dd className="text-slate-800 font-medium">
                    {lead.score ?? "—"}
                  </dd>
                </div>
                <div className="flex items-center justify-between py-2">
                  <dt className="text-slate-500">Service</dt>
                  <dd className="text-slate-700">{getLeadServiceName(lead)}</dd>
                </div>
                <div className="flex items-center justify-between py-2">
                  <dt className="text-slate-500">Booking</dt>
                  <dd className="text-right text-slate-700">
                    {primaryBooking ? (
                      <Link
                        href={`/bookings/${primaryBooking.id}`}
                        className="font-mono text-xs underline underline-offset-2 hover:text-slate-900"
                      >
                        {primaryBooking.id.slice(0, 8)}
                        {primaryBookingRange ? ` · ${primaryBookingRange}` : ""}
                      </Link>
                    ) : (
                      "—"
                    )}
                  </dd>
                </div>
                {primaryBooking && (
                  <div className="flex items-center justify-between py-2">
                    <dt className="text-slate-500">Provider</dt>
                    <dd className="text-slate-700">
                      {primaryBooking.provider_name ?? "—"}
                    </dd>
                  </div>
                )}
                <div className="flex items-center justify-between py-2">
                  <dt className="text-slate-500">Source</dt>
                  <dd className="text-slate-700">{lead.source ?? "—"}</dd>
                </div>
                <div className="flex items-center justify-between py-2">
                  <dt className="text-slate-500">Created</dt>
                  <dd className="text-slate-700">{formatDate(lead.created_at, tz)}</dd>
                </div>
                {intakeEntries.length > 0 && (
                  <>
                    <div className="py-2">
                      <dt className="text-slate-500 mb-2">Intake data</dt>
                      <dd>
                        <table className="w-full text-xs">
                          <tbody className="divide-y divide-slate-50">
                            {intakeEntries.map(([key, value]) => (
                              <tr key={key}>
                                <td className="py-1 text-slate-500 font-mono w-40">
                                  {key}
                                </td>
                                <td className="py-1 text-slate-800">
                                  {String(value)}
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </dd>
                    </div>
                  </>
                )}
                {lead.conversation_summary && (
                  <div className="py-2">
                    <dt className="text-slate-500 mb-1">Conversation summary</dt>
                    <dd className="text-sm text-slate-700 leading-relaxed whitespace-pre-wrap">
                      {lead.conversation_summary}
                    </dd>
                  </div>
                )}
              </dl>
            </CardContent>
          </Card>
        </div>

        {/* Stage update */}
        <div className="col-span-1">
          <Card>
            <CardHeader>
              <h2 className="text-sm font-semibold text-slate-900">
                Update Stage
              </h2>
            </CardHeader>
            <CardContent>
              <form action={updateStage} className="flex flex-col gap-3">
                <select
                  name="stage"
                  defaultValue={lead.stage}
                  className="w-full rounded-md border border-slate-200 bg-white px-3 py-2 text-sm text-slate-800 focus:outline-none focus:ring-2 focus:ring-slate-300"
                >
                  {Object.entries(stageLabels).map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </select>
                <button
                  type="submit"
                  className="rounded-md bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-700 transition-colors"
                >
                  Update Stage
                </button>
              </form>
            </CardContent>
          </Card>
        </div>
      </div>

      {/* Conversation thread */}
      <Card>
        <CardHeader>
          <div className="flex items-center gap-2">
            <h2 className="text-sm font-semibold text-slate-900">
              Conversation
            </h2>
            {conversation && (
              <span
                className={`rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase ${channelBadgeClass[conversation.channel] ?? "bg-slate-100 text-slate-600"}`}
              >
                {conversation.channel}
              </span>
            )}
          </div>
        </CardHeader>
        <CardContent>
          {!conversation ? (
            <p className="text-sm text-slate-400 py-4 text-center">
              No conversation linked to this lead yet.
            </p>
          ) : conversation.messages.length === 0 ? (
            <p className="text-sm text-slate-400 py-4 text-center">
              {isWaitingForPhoneTranscript
                ? "Transcript still processing..."
                : "Conversation exists but has no messages yet."}
            </p>
          ) : (
            <div className="flex h-[480px] min-h-[200px] resize-y flex-col gap-3 overflow-y-auto py-1 pr-1">
              {conversation.messages.map((msg) => {
                const isOutbound = msg.direction === "out";
                // Customer messages sit on the right, AI/owner on the left.
                const isCustomer = msg.sender_type === "customer";
                return (
                  <div
                    key={msg.id}
                    className={`flex flex-col gap-0.5 ${isCustomer ? "items-end" : "items-start"}`}
                  >
                    <span className="text-[10px] text-slate-400 px-1">
                      {msg.sender_type === "ai"
                        ? "AI Agent"
                        : msg.sender_type === "owner"
                          ? "Owner"
                          : "Customer"}
                    </span>
                    <div
                      className={`max-w-[75%] rounded-2xl px-4 py-2.5 text-sm leading-relaxed ${
                        isOutbound
                          ? "bg-slate-800 text-white"
                          : "bg-slate-100 text-slate-800"
                      } ${isCustomer ? "rounded-br-sm" : "rounded-bl-sm"}`}
                    >
                      {msg.body}
                    </div>
                    <span className="text-[10px] text-slate-400 px-1">
                      {formatTime(msg.created_at, tz)}
                    </span>
                    {msg.tool_calls_json && (
                      <span className="text-[10px] text-slate-400 px-1">
                        🔧 tool call
                      </span>
                    )}
                  </div>
                );
              })}
            </div>
          )}
          {conversation?.system_prompt && (
            <details className="mt-4 border-t border-slate-100 pt-4 text-sm">
              <summary className="cursor-pointer font-medium text-slate-700">
                System Prompt
              </summary>
              <pre className="mt-3 max-h-72 overflow-auto whitespace-pre-wrap rounded bg-slate-50 p-3 text-xs leading-relaxed text-slate-600">
                {conversation.system_prompt}
              </pre>
            </details>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
