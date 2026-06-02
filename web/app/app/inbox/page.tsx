import Link from "next/link";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page-header";
import { type Conversation } from "@/lib/api";
import { serverApi } from "@/lib/server-api";
import { requireAuth } from "@/lib/require-auth";

const demoConversations: Partial<Conversation>[] = [
  {
    id: "demo-cnv-1",
    customer_name: "Tom Johnson",
    customer_phone: "(206) 555-0101",
    lead_id: "demo-lead-1",
    channel: "chat",
    status: "open",
    latest_message_body: "Customer wants a deep cleaning next week.",
    updated_at: new Date().toISOString(),
  },
  {
    id: "demo-cnv-2",
    customer_name: "Sarah Park",
    customer_phone: "(425) 555-0188",
    lead_id: "demo-lead-2",
    channel: "phone",
    status: "closed",
    latest_message_body: "Furnace repair booked for Thursday afternoon.",
    updated_at: new Date(Date.now() - 1800000).toISOString(),
  },
];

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
  live: boolean;
}> {
  try {
    const conversations = await (await serverApi()).listConversations();
    return { conversations, live: true };
  } catch {
    return { conversations: demoConversations, live: false };
  }
}

function formatDate(iso: string | undefined) {
  if (!iso) return "—";
  return new Date(iso).toLocaleString("en-US", {
    weekday: "short",
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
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
  const { conversations, live } = await getConversations();

  return (
    <div>
      <PageHeader
        title="Inbox"
        description="Customer conversations across chat, phone, missed calls, and SMS."
      />

      {!live ? (
        <div className="mb-4 rounded-md border border-amber-200 bg-amber-50 px-4 py-2 text-xs text-amber-700">
          Showing demo data — start the API to see real conversations.
        </div>
      ) : null}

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
                        {formatDate(conversation.updated_at)}
                      </Link>
                    ) : (
                      formatDate(conversation.updated_at)
                    )}
                  </td>
                </tr>
              ))}
              {conversations.length === 0 && (
                <tr>
                  <td colSpan={6} className="px-5 py-8 text-center text-sm text-slate-400">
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
