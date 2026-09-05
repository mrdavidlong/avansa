import Link from "next/link";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page-header";
import { type Conversation } from "@/lib/api";
import { serverApi } from "@/lib/server-api";
import { requireAuth } from "@/lib/require-auth";
import { SENTIMENT_ORDER, sentimentPresentation } from "@/lib/sentiment";

const channelLabels: Record<string, string> = {
  chat: "Chat",
  phone: "Phone",
  sms: "SMS",
};

const statusBadgeClass: Record<string, string> = {
  open: "bg-blue-50 text-blue-700",
  closed: "bg-slate-100 text-slate-600",
  escalated: "bg-amber-50 text-amber-700",
};

async function getConversations(): Promise<{
  conversations: Partial<Conversation>[];
}> {
  try {
    const conversations = await (await serverApi()).listConversations();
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
 * Explains the Sentiment column: what the four labels mean, and specifically
 * how `negative` differs from `frustrated`.
 *
 * That distinction is the whole point of the column — `frustrated` is the only
 * label that implies the AI underperformed and a human should follow up — but
 * two coloured words don't convey it on their own, so it's spelled out here
 * and doubles as the colour key.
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
        <span className="font-medium text-amber-700">Negative</span> vs{" "}
        <span className="font-medium text-red-700">frustrated</span> is the one
        that matters: a customer can be unhappy because their furnace died or
        because we don&rsquo;t cover their area — nothing to fix there.{" "}
        <span className="font-medium text-red-700">Frustrated</span> means the
        AI itself let them down: they repeated themselves, were misunderstood,
        or asked for a human. Those are the ones worth calling back.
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

function conversationTitle(conversation: Partial<Conversation>) {
  return (
    conversation.customer_name ??
    conversation.customer_phone ??
    (conversation.lead_id ? `Lead ${conversation.lead_id.slice(0, 8)}` : "Unknown customer")
  );
}

export default async function InboxPage() {
  requireAuth();
  const sapi = await serverApi();
  const [{ conversations }, business] = await Promise.all([
    getConversations(),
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
          <h2 className="text-sm font-semibold text-slate-900">
            Conversations ({conversations.length})
          </h2>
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
                        <div className="font-medium text-slate-800">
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
                    ) : (
                      // Scoring is lazy (on conversation open), so a thread
                      // nobody has looked at yet legitimately has no score.
                      <span className="text-slate-400" title="Not scored yet — open the conversation to score it">
                        —
                      </span>
                    )}
                  </td>
                  <td className="max-w-xl px-5 py-3 text-slate-600">
                    {conversation.id && live ? (
                      <Link href={`/inbox/${conversation.id}`} className="block text-slate-600">
                        <span className="line-clamp-2">
                          {conversation.latest_message_body ?? "—"}
                        </span>
                      </Link>
                    ) : (
                      <span className="line-clamp-2">
                        {conversation.latest_message_body ?? "—"}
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
                  <td colSpan={7} className="px-5 py-8 text-center text-sm text-slate-400">
                    No conversations yet.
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
