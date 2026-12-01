import Link from "next/link";
import { notFound } from "next/navigation";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page-header";
import { type ContactDetail } from "@/lib/api";
import { serverApi } from "@/lib/server-api";
import { requireAuth } from "@/lib/require-auth";
import {
  callerTypeLabel,
  contactFieldLabel,
  contactStageClass,
  contactStageLabel,
  formatDateTime,
  formatPhone,
} from "../contact-format";
import { ContactEditor } from "./contact-editor";
import { DeleteContact } from "./delete-contact";
import { MergeContact } from "./merge-contact";
import { ConfirmRealContact } from "./confirm-real";

const channelLabel: Record<string, string> = { chat: "Web chat", phone: "Call", sms: "Text" };

/** An edit-history value as the owner reads it: phones formatted, blanks as "empty". */
function historyValue(field: string, value: string | null): string {
  if (!value) return "empty";
  return field === "phone" ? formatPhone(value) : value;
}

const leadStageLabel: Record<string, string> = {
  new: "New",
  qualified: "Qualified",
  booked: "Booked",
  quoted: "Quoted",
  completed: "Completed",
  lost: "Lost",
};

async function getContact(id: string): Promise<{ contact: ContactDetail | null; tz: string | null }> {
  try {
    const sapi = await serverApi();
    const [contact, business] = await Promise.all([sapi.getContact(id), sapi.getBusiness().catch(() => null)]);
    return { contact, tz: business?.timezone ?? null };
  } catch (err) {
    // A 404 (another business's or deleted contact) shows Next's not-found page.
    if (err instanceof Error && err.message.startsWith("API 404")) return { contact: null, tz: null };
    throw err;
  }
}

export default async function ContactPage({ params }: { params: { id: string } }) {
  requireAuth();
  const { contact, tz } = await getContact(params.id);
  if (contact === null) notFound();
  const title = contact.name || formatPhone(contact.phone) || "Unknown contact";
  const hasUpcomingBooking = contact.bookings.some(
    (booking) => booking.status === "scheduled" && new Date(booking.start_time).getTime() > Date.now(),
  );

  return (
    <div>
      <div className="mb-3 text-sm">
        <Link href="/contacts" className="text-slate-500 underline underline-offset-2">
          ← Contacts
        </Link>
      </div>
      <PageHeader
        title={title}
        description={contact.latest_service ? `Latest request: ${contact.latest_service}` : undefined}
        action={
          <div className="flex gap-1">
            {contact.stage ? (
              <span className={`rounded-full px-2.5 py-1 text-xs font-medium ${contactStageClass[contact.stage]}`}>
                {contactStageLabel[contact.stage]}
              </span>
            ) : null}
            {contact.is_customer ? (
              <span className="rounded-full bg-emerald-50 px-2.5 py-1 text-xs font-medium text-emerald-700">Customer</span>
            ) : null}
          </div>
        }
      />

      {contact.is_filtered ? (
        <div className="mb-6 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900">
          <span>
            Hidden from your contacts: the AI judged every conversation with them as spam, a sales
            call, a wrong number or a job seeker.
          </span>
          <ConfirmRealContact contactId={contact.id} />
        </div>
      ) : null}

      <div className="grid gap-6 lg:grid-cols-3">
        <div className="space-y-6 lg:col-span-1">
          <Card>
            <CardHeader>
              <h2 className="text-sm font-semibold text-slate-900">Details</h2>
            </CardHeader>
            <CardContent>
              <ContactEditor contact={contact} />
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <h2 className="text-sm font-semibold text-slate-900">Edit history</h2>
            </CardHeader>
            <CardContent>
              {contact.edits.length === 0 ? (
                <p className="text-sm text-slate-500">No changes yet.</p>
              ) : (
                <ul className="space-y-3 text-sm">
                  {contact.edits.map((edit) => (
                    <li key={edit.id}>
                      <div className="text-slate-900">
                        {contactFieldLabel[edit.field] ?? edit.field}:{" "}
                        <span className="text-slate-500 line-through">{historyValue(edit.field, edit.old_value)}</span> →{" "}
                        {historyValue(edit.field, edit.new_value)}
                      </div>
                      <div className="text-xs text-slate-500">
                        {edit.edited_by === "ai" ? "AI receptionist" : (edit.edited_by_email ?? "Team member")} ·{" "}
                        {formatDateTime(edit.created_at, tz)}
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </CardContent>
          </Card>

          <MergeContact contact={contact} />

          <DeleteContact contactId={contact.id} blockedByUpcomingBooking={hasUpcomingBooking} />
        </div>

        <div className="space-y-6 lg:col-span-2">
          <Card>
            <CardHeader>
              <h2 className="text-sm font-semibold text-slate-900">Requests ({contact.leads.length})</h2>
            </CardHeader>
            <CardContent>
              {contact.leads.length === 0 ? (
                <p className="text-sm text-slate-500">No service requests yet.</p>
              ) : (
                <ul className="divide-y divide-slate-100 text-sm">
                  {contact.leads.map((lead) => (
                    <li key={lead.id} className="py-3">
                      <div className="flex items-center justify-between gap-2">
                        <Link href={`/leads/${lead.id}`} className="font-medium text-slate-900 underline underline-offset-2">
                          {lead.service_name ?? "Service request"}
                        </Link>
                        <span className="text-xs text-slate-500">
                          {leadStageLabel[lead.stage] ?? lead.stage} · {formatDateTime(lead.created_at, tz)}
                        </span>
                      </div>
                      {lead.conversation_summary ? (
                        <p className="mt-1 text-slate-600">{lead.conversation_summary}</p>
                      ) : null}
                    </li>
                  ))}
                </ul>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <h2 className="text-sm font-semibold text-slate-900">Bookings ({contact.bookings.length})</h2>
            </CardHeader>
            <CardContent>
              {contact.bookings.length === 0 ? (
                <p className="text-sm text-slate-500">No bookings.</p>
              ) : (
                <ul className="divide-y divide-slate-100 text-sm">
                  {contact.bookings.map((booking) => (
                    <li key={booking.id} className="flex items-center justify-between gap-2 py-3">
                      <Link href={`/bookings/${booking.id}`} className="font-medium text-slate-900 underline underline-offset-2">
                        {booking.service_name ?? "Booking"}
                      </Link>
                      <span className="text-xs text-slate-500">
                        {formatDateTime(booking.start_time, booking.business_timezone)} · {booking.status.replace("_", " ")}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <h2 className="text-sm font-semibold text-slate-900">Conversations ({contact.conversations.length})</h2>
            </CardHeader>
            <CardContent>
              {contact.conversations.length === 0 ? (
                <p className="text-sm text-slate-500">No conversations.</p>
              ) : (
                <ul className="divide-y divide-slate-100 text-sm">
                  {contact.conversations.map((conversation) => (
                    <li key={conversation.id} className="flex items-center justify-between gap-2 py-3">
                      <Link href={`/inbox/${conversation.id}`} className="font-medium text-slate-900 underline underline-offset-2">
                        {channelLabel[conversation.channel] ?? conversation.channel}
                        {conversation.escalation_status === "needs_review" ? (
                          <span className="ml-2 rounded-full bg-red-50 px-2 py-0.5 text-xs font-medium text-red-700">
                            Needs human
                          </span>
                        ) : null}
                      </Link>
                      <span className="text-right text-xs text-slate-500">
                        {conversation.caller_type ? (
                          <span title={conversation.caller_type_reason ?? undefined}>
                            {callerTypeLabel[conversation.caller_type] ?? conversation.caller_type} ·{" "}
                          </span>
                        ) : null}
                        {formatDateTime(conversation.created_at, tz)} ·{" "}
                        {conversation.message_count > 0
                          ? `${conversation.message_count} messages`
                          : "no transcript"}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </CardContent>
          </Card>
        </div>
      </div>
    </div>
  );
}
