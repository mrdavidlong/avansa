import { redirect } from "next/navigation";
import Link from "next/link";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page-header";
import { type BookingStatus, type Conversation, type Lead } from "@/lib/api";
import { movedTextNotice } from "@/lib/moved-text-notice";
import { serverApi } from "@/lib/server-api";
import { EscalationToggle } from "@/components/escalation-toggle";
import { requireAuth } from "@/lib/require-auth";

const statusBadgeClass: Record<BookingStatus, string> = {
  scheduled: "bg-blue-50 text-blue-700",
  completed: "bg-emerald-50 text-emerald-700",
  cancelled: "bg-slate-100 text-slate-500",
  no_show: "bg-rose-50 text-rose-700",
};

const statusLabels: Record<BookingStatus, string> = {
  scheduled: "Scheduled",
  completed: "Completed",
  cancelled: "Cancelled",
  no_show: "No Show",
};

// All formatters take an explicit `tz` (IANA timezone of the owning business)
// because this file is rendered as a Server Component — Vercel's container
// runs in UTC, so toLocaleString without a `timeZone` option would render
// every booking in UTC and a 2pm-Pacific booking would show as "9pm".
// Falling back to "UTC" when the API didn't surface a timezone keeps the
// page from crashing on legacy data, but the right state is always to have
// a real tz from the backend.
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

function formatBookingRange(start: string, end: string, tz: string | null) {
  const s = new Date(start);
  const e = new Date(end);
  const day = s.toLocaleDateString("en-US", {
    weekday: "short",
    month: "short",
    day: "numeric",
    timeZone: tz ?? "UTC",
  });
  const time = (d: Date) =>
    d.toLocaleTimeString("en-US", {
      hour: "numeric",
      minute: "2-digit",
      timeZone: tz ?? "UTC",
    });
  return `${day} · ${time(s)}–${time(e)}`;
}

// Render a UTC ISO timestamp as a naive "YYYY-MM-DDTHH:mm" wall-clock string
// in the given timezone, suitable for the `defaultValue` of an HTML
// `datetime-local` input. Uses Intl.DateTimeFormat with "en-CA" because that
// locale formats dates as YYYY-MM-DD by default (other locales return
// MM/DD/YYYY which we'd have to reformat).
function toDatetimeLocalInTz(iso: string, tz: string | null): string {
  const d = new Date(iso);
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: tz ?? "UTC",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  })
    .formatToParts(d)
    .reduce<Record<string, string>>((acc, p) => {
      acc[p.type] = p.value;
      return acc;
    }, {});
  // Intl returns "24" for midnight in hour12:false — convert to "00" so the
  // datetime-local input accepts the string.
  const hour = parts.hour === "24" ? "00" : parts.hour;
  return `${parts.year}-${parts.month}-${parts.day}T${hour}:${parts.minute}`;
}

// Inverse of toDatetimeLocalInTz: take a naive "YYYY-MM-DDTHH:mm" wall-clock
// string that the user typed/picked (interpreted as wall-clock time in `tz`)
// and return the equivalent UTC Date.
//
// Trick: pretend the naive string is a UTC time; format that pretend-UTC
// instant in the target timezone to see what wall-clock it would display
// as; the difference between the two is the timezone offset for that date,
// which we add back to recover the true UTC instant.
function naiveLocalToUTC(naiveStr: string, tz: string | null): Date {
  const pretendUTC = new Date(naiveStr + ":00.000Z");
  if (!tz) return pretendUTC; // no tz info → treat naive as UTC
  // "sv-SE" formats as "YYYY-MM-DD HH:MM:SS" which is easy to re-parse.
  const tzWallClock = pretendUTC.toLocaleString("sv-SE", { timeZone: tz });
  const tzAsUTC = new Date(tzWallClock.replace(" ", "T") + "Z");
  const offsetMs = pretendUTC.getTime() - tzAsUTC.getTime();
  return new Date(pretendUTC.getTime() + offsetMs);
}

export default async function BookingDetailPage({
  params,
  searchParams,
}: {
  params: Promise<{ id: string }>;
  // texted: the save's customer_text_status (a move or cancellation), carried over the redirect.
  searchParams: Promise<{ error?: string; texted?: string }>;
}) {
  requireAuth();
  const { id } = await params;
  const { error, texted } = await searchParams;

  async function saveBooking(formData: FormData) {
    "use server";
    const newStatus = formData.get("status") as BookingStatus;
    const startRaw = formData.get("start_time") as string | null;
    const endRaw = formData.get("end_time") as string | null;
    // The hidden tz field was rendered with the business's timezone so the
    // server action can interpret the datetime-local strings correctly.
    // Without this, `new Date(startRaw)` would parse the naive string in the
    // server's (UTC) timezone — saving 2pm-as-typed would store 2pm UTC =
    // 7am Pacific, silently corrupting every edit.
    const tz = (formData.get("tz") as string | null) || null;

    const patch: { status?: BookingStatus; start_time?: string; end_time?: string } = {};
    if (newStatus) patch.status = newStatus;
    if (startRaw) patch.start_time = naiveLocalToUTC(startRaw, tz).toISOString();
    if (endRaw) patch.end_time = naiveLocalToUTC(endRaw, tz).toISOString();

    let textStatus: string | null | undefined;
    try {
      const saved = await (await serverApi()).updateBooking(id, patch);
      textStatus = saved.customer_text_status;
    } catch (err) {
      const msg = err instanceof Error ? err.message : "";
      if (msg.includes("409")) {
        redirect(`/bookings/${id}?error=overlap`);
      }
      redirect(`/bookings/${id}?error=save`);
    }
    // A time change or a cancellation texts the customer; carry the outcome so the page can say so.
    redirect(
      textStatus
        ? `/bookings/${id}?texted=${encodeURIComponent(textStatus)}`
        : `/bookings/${id}`,
    );
  }

  async function retrySync() {
    "use server";
    try {
      await (await serverApi()).resyncBooking(id);
    } catch (err) {
      const msg = err instanceof Error ? err.message : "";
      // 409 = Google Calendar still not connected — point the owner at Settings.
      redirect(`/bookings/${id}?error=${msg.includes("409") ? "not_connected" : "resync"}`);
    }
    redirect(`/bookings/${id}`);
  }

  let booking;
  let lead: Lead | null = null;
  let conversation: Conversation | null = null;

  try {
    const sapi = await serverApi();
    booking = await sapi.getBooking(id);
    if (booking.lead_id) {
      // Conversation summary lives on the lead; surface it here so owners
      // can read the call/chat context without bouncing to /leads.
      lead = await sapi.getLead(booking.lead_id).catch(() => null);
      // Most-recently-updated conversation for this lead, matching the join
      // pattern used on the Leads/Bookings list pages and the Lead detail
      // page (the API already orders by updated_at desc).
      const conversations = await sapi
        .listConversations({ leadId: booking.lead_id })
        .catch(() => []);
      conversation = conversations[0] ?? null;
    }
  } catch {
    return (
      <div>
        <PageHeader
          title="Booking not found"
          description="This booking does not exist or could not be loaded."
          action={
            <Link href="/bookings" className="text-sm text-slate-500 underline underline-offset-2 hover:text-slate-800">
              ← All Bookings
            </Link>
          }
        />
      </div>
    );
  }

  // A text status on a now-cancelled booking came from cancelling it (a cancel
  // returns before any time change is applied).
  const notice = movedTextNotice(
    texted,
    booking.customer_name,
    booking.status === "cancelled" ? "cancelled" : "moved",
  );

  return (
    <div className="space-y-6">
      <PageHeader
        title={booking.customer_name ?? `Booking ${id.slice(0, 8)}`}
        description={`${booking.service_name ?? "Service"} · ${formatBookingRange(booking.start_time, booking.end_time, booking.business_timezone)}`}
        action={
          <Link href="/bookings" className="text-sm text-slate-500 underline underline-offset-2 hover:text-slate-800">
            ← All Bookings
          </Link>
        }
      />

      {notice && (
        <div
          role="status"
          className={`rounded-md border px-4 py-3 text-sm ${
            notice.tone === "ok"
              ? "border-emerald-200 bg-emerald-50 text-emerald-800"
              : "border-amber-200 bg-amber-50 text-amber-800"
          }`}
        >
          {notice.text}
        </div>
      )}

      {error && (
        <div className="rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-800">
          {error === "overlap"
            ? "That time slot is already booked. Please choose a different date or time."
            : error === "not_connected"
            ? "Google Calendar isn't connected. Reconnect it in Settings → Appointment Booking, then retry sync."
            : error === "resync"
            ? "Couldn't sync to Google Calendar. Check the connection in Settings and try again."
            : "Could not save changes. Please try again."}
        </div>
      )}

      <div className="grid grid-cols-3 gap-6">
        {/* Booking details */}
        <div className="col-span-2">
          <Card>
            <CardHeader>
              <h2 className="text-sm font-semibold text-slate-900">Booking Details</h2>
            </CardHeader>
            <CardContent>
              <dl className="divide-y divide-slate-100 text-sm">
                <div className="flex justify-between py-2.5">
                  <dt className="text-slate-500">Status</dt>
                  <dd>
                    <span className={`rounded-full px-2 py-0.5 text-xs font-medium ${statusBadgeClass[booking.status]}`}>
                      {statusLabels[booking.status]}
                    </span>
                  </dd>
                </div>
                <div className="flex justify-between py-2.5">
                  <dt className="text-slate-500">Customer</dt>
                  <dd className="text-right text-slate-700">
                    {booking.customer_name ?? "—"}
                    {booking.customer_phone && (
                      <div className="text-xs text-slate-400">{booking.customer_phone}</div>
                    )}
                  </dd>
                </div>
                {booking.customer_address && (
                  <div className="flex justify-between py-2.5">
                    <dt className="text-slate-500">Address</dt>
                    <dd className="text-right text-slate-700">{booking.customer_address}</dd>
                  </div>
                )}
                <div className="flex justify-between py-2.5">
                  <dt className="text-slate-500">Service</dt>
                  <dd className="text-slate-700">{booking.service_name ?? "—"}</dd>
                </div>
                <div className="flex justify-between py-2.5">
                  <dt className="text-slate-500">Provider</dt>
                  <dd className="text-slate-700">{booking.provider_name ?? "—"}</dd>
                </div>
                <div className="flex justify-between py-2.5">
                  <dt className="text-slate-500">When</dt>
                  <dd className="text-slate-700">{formatBookingRange(booking.start_time, booking.end_time, booking.business_timezone)}</dd>
                </div>
                {booking.lead_id && (
                  <div className="flex justify-between py-2.5">
                    <dt className="text-slate-500">Lead</dt>
                    <dd>
                      <Link
                        href={`/leads/${booking.lead_id}`}
                        className="font-mono text-xs underline underline-offset-2 hover:text-slate-900 text-slate-700"
                      >
                        {booking.lead_id.slice(0, 8)}
                      </Link>
                    </dd>
                  </div>
                )}
                {booking.lead_id && (
                  <div className="flex justify-between py-2.5">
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
                )}
                {booking.external_system && (
                  <div className="flex justify-between py-2.5">
                    <dt className="text-slate-500">External</dt>
                    <dd className="text-slate-700">
                      {booking.external_system}
                      {booking.external_booking_id && (
                        <span className="ml-2 font-mono text-xs text-slate-400">{booking.external_booking_id}</span>
                      )}
                    </dd>
                  </div>
                )}
                {booking.meeting_url && booking.status !== "cancelled" && (
                  <div className="flex justify-between py-2.5">
                    <dt className="text-slate-500">Video meeting</dt>
                    <dd>
                      <a
                        href={booking.meeting_url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="text-sm font-medium text-blue-600 underline underline-offset-2 hover:text-blue-800"
                      >
                        Join video meeting
                      </a>
                    </dd>
                  </div>
                )}
                <div className="flex justify-between py-2.5">
                  <dt className="text-slate-500">Sync</dt>
                  <dd>
                    <span className={`rounded-full px-2 py-0.5 text-xs font-medium ${
                      booking.sync_status === "synced"
                        ? "bg-emerald-50 text-emerald-700"
                        : booking.sync_status === "error"
                        ? "bg-rose-50 text-rose-700"
                        : "bg-slate-100 text-slate-500"
                    }`}>
                      {booking.sync_status}
                    </span>
                  </dd>
                </div>
                {booking.sync_status === "error" && booking.sync_error_reason && (
                  <div className="py-2.5">
                    <p className="rounded-md bg-rose-50 px-3 py-2 text-xs text-rose-700">
                      {booking.sync_error_reason}
                    </p>
                    {booking.status !== "cancelled" && (
                      <form action={retrySync} className="mt-2">
                        <button
                          type="submit"
                          className="rounded-md border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                        >
                          Retry sync
                        </button>
                      </form>
                    )}
                  </div>
                )}
                <div className="flex justify-between py-2.5">
                  <dt className="text-slate-500">Created</dt>
                  <dd className="text-slate-700">{formatDate(booking.created_at, booking.business_timezone)}</dd>
                </div>
                <div className="flex justify-between py-2.5">
                  <dt className="text-slate-500">Updated</dt>
                  <dd className="text-slate-700">{formatDate(booking.updated_at, booking.business_timezone)}</dd>
                </div>
              </dl>
            </CardContent>
          </Card>

          {lead?.conversation_summary && (
            <Card className="mt-6">
              <CardHeader>
                <h2 className="text-sm font-semibold text-slate-900">
                  Conversation summary
                </h2>
              </CardHeader>
              <CardContent>
                <p className="whitespace-pre-wrap text-sm leading-relaxed text-slate-700">
                  {lead.conversation_summary}
                </p>
              </CardContent>
            </Card>
          )}
        </div>

        {/* Edit sidebar */}
        <div className="col-span-1">
          <Card>
            <CardHeader>
              <h2 className="text-sm font-semibold text-slate-900">Edit Booking</h2>
            </CardHeader>
            <CardContent>
              {/* No overlap check on manual time edits — owner's discretion (V1) */}
              <form action={saveBooking} className="flex flex-col gap-4">
                {/*
                  Carry the business timezone into the server action so it
                  can interpret the datetime-local inputs as wall-clock times
                  in the business's zone, not the server's (UTC) zone. See
                  the comment in saveBooking for what breaks if this is missing.
                */}
                <input type="hidden" name="tz" value={booking.business_timezone ?? ""} />

                <div className="flex flex-col gap-1">
                  <label className="text-xs font-medium text-slate-500">Status</label>
                  <select
                    name="status"
                    defaultValue={booking.status}
                    className="w-full rounded-md border border-slate-200 bg-white px-3 py-2 text-sm text-slate-700 focus:outline-none focus:ring-2 focus:ring-slate-300"
                  >
                    {(Object.keys(statusLabels) as BookingStatus[]).map((s) => (
                      <option key={s} value={s}>{statusLabels[s]}</option>
                    ))}
                  </select>
                </div>

                <div className="flex flex-col gap-1">
                  <label className="text-xs font-medium text-slate-500">Start</label>
                  <input
                    type="datetime-local"
                    name="start_time"
                    defaultValue={toDatetimeLocalInTz(booking.start_time, booking.business_timezone)}
                    className="w-full rounded-md border border-slate-200 bg-white px-3 py-2 text-sm text-slate-700 focus:outline-none focus:ring-2 focus:ring-slate-300"
                  />
                </div>

                <div className="flex flex-col gap-1">
                  <label className="text-xs font-medium text-slate-500">End</label>
                  <input
                    type="datetime-local"
                    name="end_time"
                    defaultValue={toDatetimeLocalInTz(booking.end_time, booking.business_timezone)}
                    className="w-full rounded-md border border-slate-200 bg-white px-3 py-2 text-sm text-slate-700 focus:outline-none focus:ring-2 focus:ring-slate-300"
                  />
                </div>

                <button
                  type="submit"
                  className="w-full rounded-md bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-700 transition-colors"
                >
                  Save Changes
                </button>
              </form>
            </CardContent>
          </Card>
        </div>
      </div>
    </div>
  );
}
