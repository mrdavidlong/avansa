import Link from "next/link";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page-header";
import { type Conversation } from "@/lib/api";
import { serverApi } from "@/lib/server-api";
import { EscalationToggle } from "@/components/escalation-toggle";
import { requireAuth } from "@/lib/require-auth";
import { SENTIMENT_ORDER, sentimentPresentation } from "@/lib/sentiment";

// How long after a phone call closes the Inbox shows "Processing…" for a
// missing score/transcript. End-of-call processing normally lands in well
// under a minute; 5 minutes leaves room for slow webhooks and LLM latency.
const END_OF_CALL_PROCESSING_WINDOW_MS = 5 * 60 * 1000;

const channelLabels: Record<string, string> = {
  chat: "Chat",
  phone: "Phone",
  sms: "SMS",
  email: "Email",
};

const statusBadgeClass: Record<string, string> = {
  open: "bg-blue-50 text-blue-700",
  closed: "bg-slate-100 text-slate-600",
};

async function getConversations(needsHumanOnly: boolean): Promise<{
  conversations: Partial<Conversation>[];
}> {
  try {
    const conversations = await (await serverApi()).listConversations(
      needsHumanOnly ? { escalationStatus: "needs_review" } : undefined
    );
    return { conversations };
  } catch (err) {
    // Surface real failures in Vercel runtime logs instead of masking with
    // demo data. Empty result + visible log line is much clearer than
    // hardcoded fake rows that look like a working dashboard.
    console.error("[inbox/page] failed to load conversations:", err);
    return { conversations: [] };
  }
}

// Format a UTC ISO timestamp in the business's local timezone. Without an
// explicit `timeZone`, toLocaleString uses the Server Component runtime's
// timezone, which is UTC on Vercel — every timestamp would display 7-8 hours
// off for a Pacific business.
function formatDate(iso: string | undefined, tz: string | null) {
  if (!iso) return "—";
  return new Date(iso).toLocaleString("en-US", {
    weekday: "short",
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
    timeZone: tz ?? "UTC",
  });
}

/**
 * Explains the Sentiment column and doubles as its colour key.
 *
 * The clarification that earns its space is that sentiment is about the
 * customer's feeling and nothing else — a `negative` conversation is not by
 * itself a to-do. "Needs human" is the column that asks for action.
 */
function SentimentLegend() {
  return (
    <div className="mb-6 rounded-lg border border-slate-200 bg-slate-50/60 px-4 py-3">
      <p className="text-xs text-slate-600">
        <span className="font-medium text-slate-700">Sentiment (0–100)</span>{" "}
        scores how the <em>customer</em> felt by the end of the conversation —
        not how severe their problem was. Scored when a conversation is opened.
      </p>
      <ul className="mt-2 flex flex-wrap gap-x-5 gap-y-1.5">
        {SENTIMENT_ORDER.map((label) => {
          const { badgeClass, short } = sentimentPresentation(label);
          return (
            <li key={label} className="flex items-center gap-1.5">
              <span
                className={`rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase ${badgeClass}`}
              >
                {label}
              </span>
              <span className="text-xs text-slate-500">{short}</span>
            </li>
          );
        })}
      </ul>
      <p className="mt-2 text-xs text-slate-500">
        A <span className="font-medium text-amber-700">negative</span>{" "}
        conversation isn&rsquo;t automatically something to fix — a customer can
        be unhappy because their furnace died or because we don&rsquo;t cover
        their area. For the ones that actually need you, see the{" "}
        <span className="font-medium text-amber-700">Needs human</span> column.
      </p>
    </div>
  );
}

/**
 * Sentiment badge + score for one row.
 *
 * The `title` carries the label's meaning plus the model's reason, so an owner
 * can tell "unhappy with the outcome" from "unhappy with us" on hover without
 * opening the conversation.
 */
function SentimentCell({
  label,
  score,
  reason,
  conversationId,
}: {
  label: string;
  score: number | null;
  reason: string | null;
  /** When set, the badge links to the conversation. Built inline below because
   *  `typedRoutes` only infers a template literal at the `href` site. */
  conversationId?: string;
}) {
  const { badgeClass, meaning } = sentimentPresentation(label);
  const tooltip = [meaning, reason].filter(Boolean).join("\n\n");
  const body = (
    <span className="flex items-center gap-1.5" title={tooltip || undefined}>
      <span
        className={`rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase ${badgeClass}`}
      >
        {label}
      </span>
      {score !== null && (
        <span className="text-xs font-medium text-slate-500">{score}</span>
      )}
    </span>
  );
  return conversationId ? (
    <Link href={`/inbox/${conversationId}`} className="block">
      {body}
    </Link>
  ) : (
    body
  );
}

/**
 * True when a closed phone call's end-of-call processing (transcript persist +
 * eager sentiment scoring, api/app/api/v1/vapi.py) may still be in flight.
 * Vapi's webhook delivery plus our own LLM scoring call can take longer than
 * an owner's first glance at the Inbox — the row self-corrects on refresh, so
 * this is about not showing a bare "—" that reads as "never scored" for a
 * conversation channel that's always scored automatically. Chat's lazy,
 * score-on-open model has no equivalent transient window: a "—" there really
 * does mean "nobody has opened it yet."
 *
 * Bounded by END_OF_CALL_PROCESSING_WINDOW_MS after the conversation's last
 * update (the end-of-call webhook closes it, which bumps updated_at). Past that,
 * a missing score means the eager scoring never ran (a call from before it
 * shipped) or failed — neither is "in flight", and the webhook doesn't retry,
 * so the row falls back to the "open to score" dash instead of claiming
 * "Processing…" forever.
 */
function isEndOfCallProcessingPending(conversation: Partial<Conversation>) {
  if (conversation.channel !== "phone" || conversation.status !== "closed") return false;
  if (!conversation.updated_at) return false;
  const closedAgoMs = Date.now() - new Date(conversation.updated_at).getTime();
  return closedAgoMs < END_OF_CALL_PROCESSING_WINDOW_MS;
}

function conversationTitle(conversation: Partial<Conversation>) {
  return (
    conversation.customer_name ??
    conversation.customer_phone ??
    (conversation.lead_id ? `Lead ${conversation.lead_id.slice(0, 8)}` : "Unknown customer")
  );
}

export default async function InboxPage({
  searchParams,
}: {
  searchParams?: Promise<{ view?: string }>;
}) {
  requireAuth();
  const params = await searchParams;
  const needsHumanOnly = params?.view === "needs_human";
  const sapi = await serverApi();
  const [{ conversations }, business] = await Promise.all([
    getConversations(needsHumanOnly),
    // Load business once per page render so every timestamp renders in the
    // owner's local time. Null on failure so the page still renders — falls
    // back to UTC display rather than crashing the inbox.
    sapi.getBusiness().catch(() => null),
  ]);
  const tz = business?.timezone ?? null;
  // Always treat rows as live now that the demo fallback is gone — empty list
  // shows the empty-state, real rows render with their detail links.
  const live = true;

  return (
    <div>
      <PageHeader
        title="Inbox"
        description="Customer conversations across chat, phone, missed calls, and SMS."
      />

      <SentimentLegend />

      <Card className="overflow-hidden">
        <CardHeader>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h2 className="text-sm font-semibold text-slate-900">
              Conversations ({conversations.length})
            </h2>
            <div className="inline-flex rounded-md border border-slate-200 bg-slate-50 p-1 text-sm">
              <Link
                href="/inbox"
                className={`rounded px-3 py-1 font-medium ${
                  !needsHumanOnly
                    ? "bg-white text-slate-900 shadow-sm"
                    : "text-slate-500 hover:text-slate-800"
                }`}
              >
                All
              </Link>
              <Link
                href="/inbox?view=needs_human"
                className={`rounded px-3 py-1 font-medium ${
                  needsHumanOnly
                    ? "bg-white text-slate-900 shadow-sm"
                    : "text-slate-500 hover:text-slate-800"
                }`}
              >
                Needs human
              </Link>
            </div>
          </div>
        </CardHeader>
        <CardContent className="p-0">
          <table className="w-full text-sm">
            <thead className="bg-slate-50 text-left text-xs uppercase tracking-wide text-slate-500">
              <tr>
                <th className="px-5 py-3 font-medium">Customer</th>
                <th className="px-5 py-3 font-medium">Channel</th>
                <th className="px-5 py-3 font-medium">Status</th>
                <th className="whitespace-nowrap px-5 py-3 font-medium">
                  Sentiment (0&ndash;100)
                </th>
                <th className="whitespace-nowrap px-5 py-3 font-medium">Needs Human</th>
                <th className="px-5 py-3 font-medium">Latest Message</th>
                <th className="px-5 py-3 font-medium">Lead ID</th>
                <th className="px-5 py-3 font-medium">Updated</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {conversations.map((conversation) => (
                <tr key={conversation.id} className="hover:bg-slate-50">
                  <td className="px-5 py-3">
                    {conversation.id && live ? (
                      <Link href={`/inbox/${conversation.id}`} className="block">
                        <div className="font-medium text-slate-800 underline underline-offset-2">
                          {conversationTitle(conversation)}
                        </div>
                        {conversation.customer_phone && (
                          <div className="mt-0.5 text-xs text-slate-400">
                            {conversation.customer_phone}
                          </div>
                        )}
                      </Link>
                    ) : (
                      <div>
                        <div className="font-medium text-slate-800">
                          {conversationTitle(conversation)}
                        </div>
                        {conversation.customer_phone && (
                          <div className="mt-0.5 text-xs text-slate-400">
                            {conversation.customer_phone}
                          </div>
                        )}
                      </div>
                    )}
                  </td>
                  <td className="px-5 py-3 text-slate-600">
                    {conversation.id && live ? (
                      <Link href={`/inbox/${conversation.id}`} className="block text-slate-600">
                        {channelLabels[conversation.channel ?? ""] ?? "—"}
                      </Link>
                    ) : (
                      channelLabels[conversation.channel ?? ""] ?? "—"
                    )}
                  </td>
                  <td className="px-5 py-3">
                    {conversation.id && live ? (
                      <Link href={`/inbox/${conversation.id}`} className="block">
                        <span
                          className={`rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase ${
                            statusBadgeClass[conversation.status ?? ""] ??
                            "bg-slate-100 text-slate-600"
                          }`}
                        >
                          {conversation.status ?? "—"}
                        </span>
                      </Link>
                    ) : (
                      <span
                        className={`rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase ${
                          statusBadgeClass[conversation.status ?? ""] ??
                          "bg-slate-100 text-slate-600"
                        }`}
                      >
                        {conversation.status ?? "—"}
                      </span>
                    )}
                  </td>
                  <td className="px-5 py-3">
                    {conversation.sentiment?.label ? (
                      <SentimentCell
                        label={conversation.sentiment.label}
                        score={conversation.sentiment.score}
                        reason={conversation.sentiment.reason}
                        conversationId={live ? conversation.id : undefined}
                      />
                    ) : isEndOfCallProcessingPending(conversation) ? (
                      <span className="text-slate-400" title="The call just ended — scoring runs automatically and should appear within a minute. Refresh to check.">
                        Processing…
                      </span>
                    ) : (
                      // Scoring is lazy (on conversation open), so a thread
                      // nobody has looked at yet legitimately has no score.
                      <span className="text-slate-400" title="Not scored yet — open the conversation to score it">
                        —
                      </span>
                    )}
                  </td>
                  <td className="px-5 py-3">
                    <EscalationToggle
                      conversationId={conversation.id ?? null}
                      status={conversation.escalation_status}
                      trigger={conversation.escalation_trigger}
                      reason={conversation.escalation_reason}
                      size="sm"
                    />
                  </td>
                  <td className="max-w-xl px-5 py-3 text-slate-600">
                    {conversation.id && live ? (
                      <Link href={`/inbox/${conversation.id}`} className="block text-slate-600">
                        <span className="line-clamp-2">
                          {conversation.latest_message_body ??
                            (isEndOfCallProcessingPending(conversation) ? "Processing…" : "—")}
                        </span>
                      </Link>
                    ) : (
                      <span className="line-clamp-2">
                        {conversation.latest_message_body ??
                          (isEndOfCallProcessingPending(conversation) ? "Processing…" : "—")}
                      </span>
                    )}
                  </td>
                  <td className="px-5 py-3 font-mono text-xs text-slate-500">
                    {conversation.lead_id && live ? (
                      <Link
                        href={`/leads/${conversation.lead_id}`}
                        className="underline underline-offset-2 hover:text-slate-800"
                      >
                        {conversation.lead_id.slice(0, 8)}
                      </Link>
                    ) : conversation.lead_id ? (
                      conversation.lead_id.slice(0, 8)
                    ) : (
                      "—"
                    )}
                  </td>
                  <td className="px-5 py-3 text-xs text-slate-500">
                    {conversation.id && live ? (
                      <Link href={`/inbox/${conversation.id}`} className="block text-slate-500">
                        {formatDate(conversation.updated_at, tz)}
                      </Link>
                    ) : (
                      formatDate(conversation.updated_at, tz)
                    )}
                  </td>
                </tr>
              ))}
              {conversations.length === 0 && (
                <tr>
                  <td colSpan={8} className="px-5 py-8 text-center text-sm text-slate-400">
                    {needsHumanOnly ? "Nothing needs a human right now." : "No conversations yet."}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </CardContent>
      </Card>
    </div>
  );
}
