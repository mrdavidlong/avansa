import Link from "next/link";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page-header";
import { type ConversationWithMessages, type Lead } from "@/lib/api";
import { serverApi } from "@/lib/server-api";
import { EscalationToggle } from "@/components/escalation-toggle";
import { ChatTakeover } from "@/components/chat-takeover";
import { EmailDraft, type EmailState } from "./email-draft";
import { requireAuth } from "@/lib/require-auth";
import { sentimentPresentation } from "@/lib/sentiment";

const channelBadgeClass: Record<string, string> = {
  chat: "bg-violet-50 text-violet-700",
  phone: "bg-sky-50 text-sky-700",
  sms: "bg-amber-50 text-amber-700",
  email: "bg-emerald-50 text-emerald-700",
};

const statusBadgeClass: Record<string, string> = {
  open: "bg-blue-50 text-blue-700",
  closed: "bg-slate-100 text-slate-600",
};

const escalationTriggerLabel: Record<string, string> = {
  customer_requested: "Customer asked for a person",
  agent_judgment: "The AI flagged this one",
  emergency: "Emergency",
};

const ownerAlertEventLabel: Record<string, string> = {
  escalation: "Needs-human alert",
  lead: "New-lead alert",
  booking: "New-booking alert",
  claimed: "Claimed note",
};

// Keyed by the send_sms status recorded at send time. "sent" only means Twilio
// accepted the text — see ownerAlertDeliveryStatus below for what happened after.
const ownerAlertStatus: Record<string, { label: string; className: string }> = {
  sent: { label: "Sent", className: "text-emerald-700" },
  skipped_no_creds: { label: "Not sent — SMS not configured", className: "text-amber-700" },
  opted_out: { label: "Not sent — number opted out", className: "text-amber-700" },
  invalid_number: { label: "Not sent — invalid number", className: "text-red-700" },
  error: { label: "Failed", className: "text-red-700" },
  no_phone: { label: "Not texted — no alert phone set", className: "text-amber-700" },
};

// Keyed by the email fallback's status (sent when the alert text didn't reach
// the owner). Only rendered when a fallback was attempted.
const ownerAlertFallbackStatus: Record<string, { label: string; className: string }> = {
  sent: { label: "Emailed", className: "text-emerald-700" },
  skipped_no_creds: { label: "Email not configured", className: "text-amber-700" },
  no_recipient: { label: "No owner email on file", className: "text-red-700" },
  error: { label: "Email failed", className: "text-red-700" },
};

// One ring of a live transfer, from conversation.state_json.live_transfer
// (api/app/services/live_transfer.py): who, when, and what happened.
interface TransferAttempt {
  name: string;
  at: string;
  outcome: "ringing" | "accepted" | "no_answer" | "declined";
}

const transferOutcomeLabel: Record<string, { label: string; className: string }> = {
  accepted: { label: "took the call", className: "text-emerald-700" },
  no_answer: { label: "no answer", className: "text-amber-700" },
  declined: { label: "picked up, didn't press 1", className: "text-amber-700" },
  ringing: { label: "ringing", className: "text-slate-500" },
};

// Keyed by Twilio's MessageStatus, reported later via the status callback
// (POST /api/v1/sms/status). Only rendered when present on the alert.
const ownerAlertDeliveryStatus: Record<string, { label: string; className: string }> = {
  delivered: { label: "Delivered", className: "text-emerald-700" },
  undelivered: { label: "Undelivered", className: "text-red-700" },
  failed: { label: "Failed", className: "text-red-700" },
  sent: { label: "Sent to carrier", className: "text-slate-600" },
  sending: { label: "Sending", className: "text-slate-600" },
  queued: { label: "Queued", className: "text-slate-600" },
};

// Sentiment badge styling + label meanings live in @/lib/sentiment, shared with
// the inbox list so the two views can't disagree about what a label means.

// All formatters take an explicit business timezone. Without it, the Server
// Component runtime (UTC on Vercel) renders every timestamp 7-8 hours off
// for a Pacific business. See bookings/[id]/page.tsx for the same pattern.
function formatDate(iso: string, tz: string | null) {
  return new Date(iso).toLocaleString("en-US", {
    weekday: "short",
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

function conversationTitle(conversation: ConversationWithMessages) {
  return (
    conversation.customer_name ??
    conversation.customer_phone ??
    (conversation.lead_id ? `Lead ${conversation.lead_id.slice(0, 8)}` : "Unknown customer")
  );
}

export default async function InboxConversationPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  requireAuth();
  const { id } = await params;

  let conversation: ConversationWithMessages;
  let lead: Lead | null = null;
  let tz: string | null = null;
  try {
    const sapi = await serverApi();
    const [conv, business] = await Promise.all([
      sapi.getConversation(id),
      sapi.getBusiness().catch(() => null),
    ]);
    conversation = conv;
    tz = business?.timezone ?? null;
    if (conversation.lead_id) {
      lead = await sapi.getLead(conversation.lead_id).catch(() => null);
    }
  } catch {
    return (
      <div>
        <PageHeader
          title="Conversation not found"
          description="This conversation does not exist or could not be loaded."
          action={
            <Link
              href="/inbox"
              className="text-sm text-slate-500 underline underline-offset-2 hover:text-slate-800"
            >
              ← Inbox
            </Link>
          }
        />
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title={conversationTitle(conversation)}
        description={`Updated ${formatDate(conversation.updated_at, tz)}`}
        action={
          <Link
            href="/inbox"
            className="text-sm text-slate-500 underline underline-offset-2 hover:text-slate-800"
          >
            ← Inbox
          </Link>
        }
      />

      {conversation.escalation_status === "needs_review" && (
        <div className="rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          <div className="font-semibold">
            Needs human —{" "}
            {escalationTriggerLabel[conversation.escalation_trigger ?? ""] ??
              "Flagged for follow-up"}
          </div>
          {conversation.escalation_reason && (
            <div className="mt-1">{conversation.escalation_reason}</div>
          )}
          <div className="mt-1 text-xs">
            {conversation.escalation_claimed_by
              ? `Claimed by ${conversation.escalation_claimed_by}${
                  conversation.escalation_claimed_at
                    ? ` · ${formatTime(conversation.escalation_claimed_at, tz)}`
                    : ""
                }`
              : "Nobody has claimed it yet"}
          </div>
          <div className="mt-2">
            <EscalationToggle
              conversationId={conversation.id}
              status={conversation.escalation_status}
              trigger={conversation.escalation_trigger}
              reason={conversation.escalation_reason}
            />
          </div>
        </div>
      )}

      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_320px]">
        <Card>
          <CardHeader>
            <div className="flex items-center gap-2">
              <h2 className="text-sm font-semibold text-slate-900">
                Transcript
              </h2>
              <span
                className={`rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase ${
                  channelBadgeClass[conversation.channel] ?? "bg-slate-100 text-slate-600"
                }`}
              >
                {conversation.channel}
              </span>
            </div>
          </CardHeader>
          <CardContent>
            {conversation.channel === "email" && (
              <div className="mb-3">
                <EmailDraft
                  conversationId={conversation.id}
                  emailState={(conversation.state_json?.email ?? null) as EmailState | null}
                />
              </div>
            )}
            {conversation.channel === "chat" && (
              <div className="mb-3">
                <ChatTakeover
                  conversationId={conversation.id}
                  takenOverBy={conversation.taken_over_by ?? null}
                  visitorSeenAt={conversation.visitor_seen_at ?? null}
                />
              </div>
            )}
            {conversation.messages.length === 0 ? (
              <p className="py-8 text-center text-sm text-slate-400">
                {conversation.channel === "phone"
                  ? "Transcript still processing..."
                  : "Conversation exists but has no messages yet."}
              </p>
            ) : (
              <div className="flex max-h-[680px] flex-col gap-3 overflow-y-auto py-1 pr-1">
                {conversation.messages.map((msg) => {
                  const isOutbound = msg.direction === "out";
                  // Customer messages sit on the right, AI/owner on the left.
                  const isCustomer = msg.sender_type === "customer";
                  return (
                    <div
                      key={msg.id}
                      className={`flex flex-col gap-0.5 ${
                        isCustomer ? "items-end" : "items-start"
                      }`}
                    >
                      <span className="px-1 text-[10px] text-slate-400">
                        {msg.sender_type === "ai"
                          ? "AI Agent"
                          : msg.sender_type === "owner"
                            ? (msg.sender_name ?? "Owner")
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
                      <span className="px-1 text-[10px] text-slate-400">
                        {formatTime(msg.created_at, tz)}
                      </span>
                      {msg.tool_calls_json && (
                        <span className="px-1 text-[10px] text-slate-400">
                          tool call
                        </span>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <h2 className="text-sm font-semibold text-slate-900">
              Conversation Details
            </h2>
          </CardHeader>
          <CardContent>
            <dl className="divide-y divide-slate-100 text-sm">
              <div className="flex items-center justify-between py-2">
                <dt className="text-slate-500">Status</dt>
                <dd>
                  <span
                    className={`rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase ${
                      statusBadgeClass[conversation.status] ?? "bg-slate-100 text-slate-600"
                    }`}
                  >
                    {conversation.status}
                  </span>
                </dd>
              </div>
              <div className="py-2">
                <div className="flex items-center justify-between">
                  <dt className="text-slate-500">Sentiment</dt>
                  <dd>
                    {conversation.sentiment?.label ? (
                      <span className="flex items-center gap-1.5">
                        <span
                          className={`rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase ${
                            sentimentPresentation(conversation.sentiment.label).badgeClass
                          }`}
                        >
                          {conversation.sentiment.label}
                        </span>
                        {conversation.sentiment.score !== null && (
                          <span className="text-xs font-medium text-slate-500">
                            {conversation.sentiment.score}/100
                          </span>
                        )}
                      </span>
                    ) : (
                      <span className="text-slate-400">—</span>
                    )}
                  </dd>
                </div>
                {conversation.sentiment?.label && (
                  <>
                    {/* Two different things, so they're labelled and visually
                        separated: the model's finding about THIS conversation
                        (specific, actionable) comes first; the definition of
                        the label itself (identical on every conversation with
                        this label) is reference material below it. */}
                    {conversation.sentiment.reason && (
                      <p className="mt-1.5 text-xs leading-relaxed text-slate-600">
                        <span className="font-medium text-slate-500">Why: </span>
                        {conversation.sentiment.reason}
                      </p>
                    )}
                    <p className="mt-2 border-t border-slate-100 pt-2 text-[11px] italic leading-relaxed text-slate-400">
                      &ldquo;{conversation.sentiment.label}&rdquo; means:{" "}
                      {sentimentPresentation(conversation.sentiment.label).meaning}
                    </p>
                  </>
                )}
              </div>
              <div className="flex items-center justify-between py-2">
                <dt className="text-slate-500">Needs Human</dt>
                <dd className="text-right">
                  <EscalationToggle
                    conversationId={conversation.id}
                    status={conversation.escalation_status}
                    trigger={conversation.escalation_trigger}
                    reason={conversation.escalation_reason}
                  />
                  {conversation.escalation_status === "handled" &&
                    conversation.escalation_handled_at && (
                      <div className="mt-0.5 text-xs text-slate-400">
                        Handled {formatDate(conversation.escalation_handled_at, tz)}
                      </div>
                    )}
                </dd>
              </div>
              {(() => {
                const transfer = (conversation.state_json?.live_transfer ?? null) as {
                  attempts?: TransferAttempt[];
                  status?: string;
                } | null;
                if (!transfer) return null;
                return (
                  <div className="flex items-start justify-between gap-4 py-2">
                    <dt className="text-slate-500">Live transfer</dt>
                    <dd className="text-right text-xs">
                      <ul className="space-y-1">
                        {(transfer.attempts ?? []).map((attempt, index) => {
                          const outcome = transferOutcomeLabel[attempt.outcome] ?? {
                            label: attempt.outcome,
                            className: "text-slate-500",
                          };
                          return (
                            <li key={`${attempt.at}-${index}`}>
                              Rang {attempt.name} {formatTime(attempt.at, tz)}:{" "}
                              <span className={outcome.className}>{outcome.label}</span>
                            </li>
                          );
                        })}
                      </ul>
                      {transfer.status === "nobody_answered" && (
                        <div className="mt-1 text-red-700">Nobody answered; urgent alert sent</div>
                      )}
                      {transfer.status === "handover_failed" && (
                        <div className="mt-1 text-red-700">
                          Couldn&apos;t put the call through; urgent alert sent
                        </div>
                      )}
                      {transfer.status === "handing_over" && (
                        <div className="mt-1 text-slate-500">Putting the call through…</div>
                      )}
                    </dd>
                  </div>
                );
              })()}
              <div className="flex items-start justify-between gap-4 py-2">
                <dt className="text-slate-500">Owner Alerts</dt>
                <dd className="text-right">
                  {(conversation.owner_notifications ?? []).length === 0 ? (
                    <span className="text-slate-700">None sent</span>
                  ) : (
                    <ul className="space-y-1.5">
                      {(conversation.owner_notifications ?? []).map((alert, index) => {
                        const status = ownerAlertStatus[alert.status ?? ""] ?? {
                          label: alert.status ?? "Unknown",
                          className: "text-slate-500",
                        };
                        const delivery = alert.delivery_status
                          ? (ownerAlertDeliveryStatus[alert.delivery_status] ?? {
                              label: alert.delivery_status,
                              className: "text-slate-500",
                            })
                          : null;
                        return (
                          <li key={alert.sid ?? `${alert.sent_at}-${index}`} className="text-xs">
                            <div className="font-medium text-slate-800">
                              {ownerAlertEventLabel[alert.event ?? ""] ?? "Alert"} to{" "}
                              {alert.to ?? "owner"}
                            </div>
                            <div className="text-slate-400">
                              <span className={status.className}>{status.label}</span>
                              {alert.sent_at && ` · ${formatTime(alert.sent_at, tz)}`}
                            </div>
                            {delivery && (
                              <div className="text-slate-400">
                                Delivery: <span className={delivery.className}>{delivery.label}</span>
                                {alert.delivery_error_code && ` (${alert.delivery_error_code})`}
                              </div>
                            )}
                            {alert.fallback_status && (
                              <div className="text-slate-400">
                                Fallback:{" "}
                                <span
                                  className={
                                    ownerAlertFallbackStatus[alert.fallback_status]?.className ??
                                    "text-slate-500"
                                  }
                                >
                                  {ownerAlertFallbackStatus[alert.fallback_status]?.label ??
                                    alert.fallback_status}
                                </span>
                                {(alert.fallback_to ?? []).length > 0 &&
                                  ` to ${(alert.fallback_to ?? []).join(", ")}`}
                              </div>
                            )}
                          </li>
                        );
                      })}
                    </ul>
                  )}
                </dd>
              </div>
              <div className="flex items-center justify-between py-2">
                <dt className="text-slate-500">Customer</dt>
                <dd className="text-right font-medium text-slate-800">
                  {conversation.customer_name ?? "—"}
                </dd>
              </div>
              <div className="flex items-center justify-between py-2">
                <dt className="text-slate-500">Phone</dt>
                <dd className="text-slate-700">{conversation.customer_phone ?? "—"}</dd>
              </div>
              <div className="flex items-center justify-between py-2">
                <dt className="text-slate-500">Lead ID</dt>
                <dd className="font-mono text-xs text-slate-500">
                  {conversation.lead_id ? (
                    <Link
                      href={`/leads/${conversation.lead_id}`}
                      className="underline underline-offset-2 hover:text-slate-800"
                    >
                      {conversation.lead_id.slice(0, 8)}
                    </Link>
                  ) : (
                    "—"
                  )}
                </dd>
              </div>
              <div className="flex items-center justify-between py-2">
                <dt className="text-slate-500">Created</dt>
                <dd className="text-right text-slate-700">
                  {formatDate(conversation.created_at, tz)}
                </dd>
              </div>
              <div className="flex items-center justify-between py-2">
                <dt className="text-slate-500">Updated</dt>
                <dd className="text-right text-slate-700">
                  {formatDate(conversation.updated_at, tz)}
                </dd>
              </div>
              {lead?.conversation_summary && (
                <div className="py-2">
                  <dt className="text-slate-500 mb-1">Conversation summary</dt>
                  <dd className="text-sm text-slate-700 leading-relaxed whitespace-pre-wrap">
                    {lead.conversation_summary}
                  </dd>
                </div>
              )}
              {conversation.system_prompt && (
                <div className="py-2">
                  <dt className="text-slate-500">System Prompt</dt>
                  <dd className="mt-2">
                    <details>
                      <summary className="cursor-pointer text-right text-sm font-medium text-slate-700">
                        View prompt
                      </summary>
                      <pre className="mt-3 max-h-72 overflow-auto whitespace-pre-wrap rounded bg-slate-50 p-3 text-xs leading-relaxed text-slate-600">
                        {conversation.system_prompt}
                      </pre>
                    </details>
                  </dd>
                </div>
              )}
            </dl>
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
