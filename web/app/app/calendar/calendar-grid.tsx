"use client";

import * as Dialog from "@radix-ui/react-dialog";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useRef, useState } from "react";
import { api, type Booking, type CalendarGoogleEvent } from "@/lib/api";
import {
  addDays,
  layoutDay,
  snapMinutes,
  spanOnDay,
  visibleHours,
  zonedPosition,
  zonedTimeToUtc,
  type DaySpan,
  type Placement,
} from "@/lib/calendar-layout";
import { movedTextNotice, type MovedTextNotice } from "@/lib/moved-text-notice";

// Height of one hour row, in pixels.
const HOUR_PX = 48;
// Hours shown when nothing falls outside them; the grid widens to fit items.
const DEFAULT_START_HOUR = 7;
const DEFAULT_END_HOUR = 19;
// Drags snap to quarter hours, the granularity owners book in.
const SNAP_MINUTES = 15;
// A press that moves less than this is a click (open the booking), not a drag.
const DRAG_THRESHOLD_PX = 4;
// Shortest block drawn, so a 15-minute booking still has room for its label.
const MIN_BLOCK_PX = 22;
// How often the "now" line moves.
const NOW_TICK_MS = 60_000;

/** One block in a day column: a booking or a Google event, with its slice of that day. */
type GridItem =
  | { kind: "booking"; key: string; span: DaySpan; booking: Booking }
  | { kind: "google"; key: string; span: DaySpan; event: CalendarGoogleEvent };

/** A booking being dragged: where the press started and how far it has moved, snapped. */
interface DragState {
  booking: Booking;
  dayIndex: number; // column the press started in
  originX: number; // pointer position at press, px
  originY: number;
  deltaDays: number; // whole columns moved
  deltaMinutes: number; // minutes moved, snapped to SNAP_MINUTES
  moved: boolean; // passed DRAG_THRESHOLD_PX at some point
}

/** A drop waiting for the owner to confirm in the dialog. */
interface PendingMove {
  booking: Booking;
  newStart: Date;
  newEnd: Date;
}

function formatTime(instant: string | Date, tz: string): string {
  return new Date(instant).toLocaleTimeString("en-US", {
    hour: "numeric",
    minute: "2-digit",
    timeZone: tz,
  });
}

function formatDayAndTime(instant: string | Date, tz: string): string {
  return new Date(instant).toLocaleString("en-US", {
    weekday: "short",
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
    timeZone: tz,
  });
}

/** Column header label for a plain local day, e.g. "Mon 16". */
function dayLabel(day: string): { weekday: string; dayOfMonth: string } {
  const date = new Date(`${day}T12:00:00Z`);
  return {
    weekday: date.toLocaleDateString("en-US", { weekday: "short", timeZone: "UTC" }),
    dayOfMonth: date.toLocaleDateString("en-US", { day: "numeric", timeZone: "UTC" }),
  };
}

/**
 * Owner-facing reason a move failed. The API's 409 detail names technician and
 * booking UUIDs and UTC times, so a conflict gets plain words instead; other
 * errors show the API's `detail` (or the raw message when there's no JSON body).
 */
function moveErrorMessage(err: unknown, booking: Booking): string {
  const message = err instanceof Error ? err.message : String(err);
  if (message.startsWith("API 409")) {
    const who = booking.provider_name ?? "this technician";
    return `That time overlaps another booking for ${who}. Pick a different time.`;
  }
  const body = message.replace(/^API \d+:\s*/, "");
  try {
    const parsed = JSON.parse(body) as { detail?: unknown };
    if (typeof parsed.detail === "string") return parsed.detail;
  } catch {
    // Not JSON: the raw message is the best we have, returned below.
  }
  return message;
}

/** Owners can move a booking only while it's still upcoming and scheduled. */
function isMovable(booking: Booking, nowMs: number): boolean {
  return booking.status === "scheduled" && Date.parse(booking.start_time) > nowMs;
}

const BOOKING_STYLES: Record<string, string> = {
  scheduled: "border-blue-500 bg-blue-50 text-blue-950",
  completed: "border-emerald-500 bg-emerald-50 text-emerald-950",
  no_show: "border-amber-500 bg-amber-50 text-amber-950",
};

// Diagonal stripes mark Google time that blocks the AI's availability.
const BUSY_STRIPES = {
  backgroundImage:
    "repeating-linear-gradient(135deg, rgb(226 232 240) 0 6px, rgb(241 245 249) 6px 12px)",
};

/**
 * Week/day time grid for /calendar.
 *
 * Bookings can be dragged to a new time or day (after a confirm dialog), which
 * goes through PATCH /bookings/{id}: the same overlap checks and Google sync
 * as editing on the booking page. Google events are read-only on purpose:
 * Avansa never edits the owner's own calendar entries; the dialog links to
 * Google instead.
 */
export function CalendarGrid({
  days,
  today,
  timezone,
  bookings,
  googleEvents,
}: {
  days: string[]; // visible business-local days, "YYYY-MM-DD", in order
  today: string; // business-local today, "YYYY-MM-DD"
  timezone: string; // the business's IANA timezone
  bookings: Booking[];
  googleEvents: CalendarGoogleEvent[];
}) {
  const router = useRouter();
  const columnsRef = useRef<HTMLDivElement>(null);
  // Set when a drag ends, so the click the browser fires right after it
  // doesn't also open the booking.
  const suppressClickRef = useRef(false);
  // Null until mounted: the server's clock and the browser's differ, so
  // anything time-dependent (the now line, which bookings can be dragged)
  // renders only on the client to keep hydration consistent.
  const [nowMs, setNowMs] = useState<number | null>(null);
  const [drag, setDrag] = useState<DragState | null>(null);
  const [pending, setPending] = useState<PendingMove | null>(null);
  const [saving, setSaving] = useState(false);
  const [moveError, setMoveError] = useState<string | null>(null);
  // After a move: whether the customer was texted the new time.
  const [moveNotice, setMoveNotice] = useState<MovedTextNotice | null>(null);
  const [selectedEvent, setSelectedEvent] = useState<CalendarGoogleEvent | null>(null);

  useEffect(() => {
    setNowMs(Date.now());
    const timer = setInterval(() => setNowMs(Date.now()), NOW_TICK_MS);
    return () => clearInterval(timer);
  }, []);

  // Per-day items with their side-by-side placement, plus all-day Google events.
  const { columns, allDay, firstHour, lastHour } = useMemo(() => {
    const columns = days.map((day) => {
      const items: GridItem[] = [];
      for (const booking of bookings) {
        const span = spanOnDay(booking.start_time, booking.end_time, day, timezone);
        if (span) items.push({ kind: "booking", key: `b:${booking.id}`, span, booking });
      }
      for (const event of googleEvents) {
        if (event.all_day) continue;
        const span = spanOnDay(event.start, event.end, day, timezone);
        if (span) items.push({ kind: "google", key: `g:${event.id}`, span, event });
      }
      const placements = new Map<string, Placement>(
        layoutDay(items.map((item) => ({ id: item.key, ...item.span }))).map((p) => [p.id, p]),
      );
      return { day, items, placements };
    });
    const allDay = days.map((day) =>
      googleEvents.filter(
        (event) => event.all_day && spanOnDay(event.start, event.end, day, timezone) !== null,
      ),
    );
    const [firstHour, lastHour] = visibleHours(
      columns.flatMap((column) => column.items.map((item) => item.span)),
      DEFAULT_START_HOUR,
      DEFAULT_END_HOUR,
    );
    return { columns, allDay, firstHour, lastHour };
  }, [days, bookings, googleEvents, timezone]);

  const hours = Array.from({ length: lastHour - firstHour }, (_, i) => firstHour + i);
  const gridHeight = hours.length * HOUR_PX;
  const minutesToPx = (minutes: number) => ((minutes - firstHour * 60) / 60) * HOUR_PX;
  const hasAllDay = allDay.some((events) => events.length > 0);
  const nowPosition = nowMs === null ? null : zonedPosition(new Date(nowMs), timezone);

  /** Where a drag would put the booking: its old wall-clock time shifted by the drag. */
  function droppedTimes(state: DragState): { newStart: Date; newEnd: Date } {
    const { booking } = state;
    const start = zonedPosition(booking.start_time, timezone);
    const newStart = zonedTimeToUtc(
      addDays(start.date, state.deltaDays),
      start.minutes + state.deltaMinutes,
      timezone,
    );
    const durationMs = Date.parse(booking.end_time) - Date.parse(booking.start_time);
    return { newStart, newEnd: new Date(newStart.getTime() + durationMs) };
  }

  function onBookingPointerDown(
    event: React.PointerEvent<HTMLDivElement>,
    booking: Booking,
    dayIndex: number,
  ) {
    // A drag that ended without a follow-up click mustn't swallow this one.
    suppressClickRef.current = false;
    // Mouse and pen only. On a phone a finger on a booking should scroll the
    // grid, and a stray swipe mustn't start a move; a tap opens the booking,
    // whose page can reschedule it.
    if (event.button !== 0 || event.pointerType === "touch") return;
    event.currentTarget.setPointerCapture(event.pointerId);
    setDrag({
      booking,
      dayIndex,
      originX: event.clientX,
      originY: event.clientY,
      deltaDays: 0,
      deltaMinutes: 0,
      moved: false,
    });
  }

  function onBookingPointerMove(event: React.PointerEvent<HTMLDivElement>) {
    if (!drag || nowMs === null || !isMovable(drag.booking, nowMs)) return;
    const dx = event.clientX - drag.originX;
    const dy = event.clientY - drag.originY;
    const moved =
      drag.moved || Math.abs(dx) > DRAG_THRESHOLD_PX || Math.abs(dy) > DRAG_THRESHOLD_PX;
    const columnWidth = (columnsRef.current?.getBoundingClientRect().width ?? 0) / days.length;
    const rawDays = columnWidth > 0 ? Math.round(dx / columnWidth) : 0;
    // Keep the drop inside the visible days.
    const deltaDays = Math.min(Math.max(rawDays, -drag.dayIndex), days.length - 1 - drag.dayIndex);
    const deltaMinutes = snapMinutes((dy / HOUR_PX) * 60, SNAP_MINUTES);
    setDrag({ ...drag, moved, deltaDays, deltaMinutes });
  }

  function onBookingPointerUp(booking: Booking) {
    const state = drag;
    setDrag(null);
    if (!state || !state.moved) return; // a plain click; onClick opens the booking
    suppressClickRef.current = true;
    if (state.deltaDays === 0 && state.deltaMinutes === 0) return;
    setMoveError(null);
    setPending({ booking, ...droppedTimes(state) });
  }

  async function confirmMove() {
    if (!pending) return;
    setSaving(true);
    setMoveError(null);
    try {
      const moved = await api.updateBooking(pending.booking.id, {
        start_time: pending.newStart.toISOString(),
        end_time: pending.newEnd.toISOString(),
      });
      setMoveNotice(movedTextNotice(moved.customer_text_status, pending.booking.customer_name));
      setPending(null);
      router.refresh();
    } catch (err) {
      setMoveError(moveErrorMessage(err, pending.booking));
    } finally {
      setSaving(false);
    }
  }

  const pendingInPast = pending !== null && pending.newStart.getTime() <= (nowMs ?? Date.now());

  return (
    <>
      {moveNotice ? (
        <div
          role="status"
          className={`mb-3 flex items-start justify-between gap-3 rounded-md border px-4 py-2 text-sm ${
            moveNotice.tone === "ok"
              ? "border-emerald-200 bg-emerald-50 text-emerald-800"
              : "border-amber-200 bg-amber-50 text-amber-800"
          }`}
        >
          <span>{moveNotice.text}</span>
          <button
            type="button"
            aria-label="Dismiss"
            onClick={() => setMoveNotice(null)}
            className="shrink-0 text-current opacity-60 hover:opacity-100"
          >
            ×
          </button>
        </div>
      ) : null}
      <div className="overflow-x-auto">
        <div className={days.length > 1 ? "min-w-[720px]" : undefined}>
          {/* Day headers */}
          <div className="flex border-b border-slate-200">
            <div className="w-14 shrink-0" />
            {days.map((day) => {
              const { weekday, dayOfMonth } = dayLabel(day);
              const isToday = day === today;
              return (
                <div key={day} className="flex-1 border-l border-slate-100 py-2 text-center">
                  <div className="text-xs uppercase tracking-wide text-slate-500">{weekday}</div>
                  <div
                    className={`mx-auto mt-0.5 flex h-7 w-7 items-center justify-center rounded-full text-sm font-semibold ${
                      isToday ? "bg-blue-600 text-white" : "text-slate-900"
                    }`}
                  >
                    {dayOfMonth}
                  </div>
                </div>
              );
            })}
          </div>

          {/* All-day Google events (vacations, holidays) */}
          {hasAllDay ? (
            <div className="flex border-b border-slate-200">
              <div className="w-14 shrink-0 py-1 pr-2 text-right text-[10px] uppercase text-slate-400">
                All day
              </div>
              {allDay.map((events, index) => (
                <div key={days[index]} className="flex-1 space-y-1 border-l border-slate-100 p-1">
                  {events.map((event) => (
                    <button
                      key={event.id}
                      type="button"
                      onClick={() => setSelectedEvent(event)}
                      className={`block w-full truncate rounded px-1.5 py-0.5 text-left text-xs text-slate-700 ${
                        event.busy ? "" : "border border-dashed border-slate-300 bg-white"
                      }`}
                      style={event.busy ? BUSY_STRIPES : undefined}
                    >
                      {event.title}
                    </button>
                  ))}
                </div>
              ))}
            </div>
          ) : null}

          {/* Time grid */}
          <div className="flex">
            <div className="relative w-14 shrink-0" style={{ height: gridHeight }}>
              {hours.map((hour) => (
                <div
                  key={hour}
                  className="absolute right-2 -translate-y-1/2 text-[10px] text-slate-400"
                  style={{ top: (hour - firstHour) * HOUR_PX }}
                >
                  {hour === firstHour
                    ? ""
                    : new Date(Date.UTC(2000, 0, 1, hour)).toLocaleTimeString("en-US", {
                        hour: "numeric",
                        timeZone: "UTC",
                      })}
                </div>
              ))}
            </div>
            <div ref={columnsRef} className="flex flex-1">
              {columns.map(({ day, items, placements }, dayIndex) => (
                <div
                  key={day}
                  className="relative flex-1 border-l border-slate-100"
                  style={{ height: gridHeight }}
                >
                  {hours.map((hour) => (
                    <div
                      key={hour}
                      className="absolute inset-x-0 border-t border-slate-100"
                      style={{ top: (hour - firstHour) * HOUR_PX }}
                    />
                  ))}

                  {items.map((item) => {
                    const placement = placements.get(item.key);
                    const lane = placement?.lane ?? 0;
                    const laneCount = placement?.laneCount ?? 1;
                    const top = minutesToPx(item.span.startMin);
                    const height = Math.max(
                      minutesToPx(item.span.endMin) - top,
                      MIN_BLOCK_PX,
                    );
                    const position = {
                      top,
                      height,
                      left: `calc(${(lane / laneCount) * 100}% + 2px)`,
                      width: `calc(${100 / laneCount}% - 4px)`,
                    };

                    if (item.kind === "google") {
                      const { event } = item;
                      return (
                        <button
                          key={item.key}
                          type="button"
                          onClick={() => setSelectedEvent(event)}
                          className={`absolute overflow-hidden rounded px-1.5 py-0.5 text-left text-xs text-slate-600 ${
                            event.busy ? "" : "border border-dashed border-slate-300 bg-white/80"
                          }`}
                          style={{ ...position, ...(event.busy ? BUSY_STRIPES : {}) }}
                        >
                          <div className="truncate font-medium">{event.title}</div>
                          <div className="truncate text-[10px]">
                            {formatTime(event.start, timezone)}
                          </div>
                        </button>
                      );
                    }

                    const { booking } = item;
                    const movable = nowMs !== null && isMovable(booking, nowMs);
                    const dragging = drag?.booking.id === booking.id && drag.moved;
                    const preview = dragging && drag ? droppedTimes(drag) : null;
                    const columnWidth =
                      (columnsRef.current?.getBoundingClientRect().width ?? 0) / days.length;
                    return (
                      <div
                        key={item.key}
                        role="link"
                        tabIndex={0}
                        aria-label={`Booking: ${booking.customer_name ?? "Customer"}, ${formatDayAndTime(booking.start_time, timezone)}`}
                        onPointerDown={(event) => onBookingPointerDown(event, booking, dayIndex)}
                        onPointerMove={onBookingPointerMove}
                        onPointerUp={() => onBookingPointerUp(booking)}
                        onPointerCancel={() => setDrag(null)}
                        onClick={() => {
                          if (suppressClickRef.current) {
                            suppressClickRef.current = false;
                            return;
                          }
                          router.push(`/bookings/${booking.id}`);
                        }}
                        onKeyDown={(event) => {
                          if (event.key === "Enter") router.push(`/bookings/${booking.id}`);
                        }}
                        title={booking.sync_status === "error" ? booking.sync_error_reason ?? "Google sync failed" : undefined}
                        className={`absolute select-none overflow-hidden rounded border-l-4 px-1.5 py-0.5 text-xs shadow-sm ${
                          BOOKING_STYLES[booking.status] ?? BOOKING_STYLES.scheduled
                        } ${movable ? "cursor-grab" : "cursor-pointer"} ${
                          dragging ? "z-20 cursor-grabbing opacity-90 ring-2 ring-blue-400" : "z-10"
                        }`}
                        style={{
                          ...position,
                          transform:
                            dragging && drag
                              ? `translate(${drag.deltaDays * columnWidth}px, ${(drag.deltaMinutes / 60) * HOUR_PX}px)`
                              : undefined,
                        }}
                      >
                        <div className="flex items-center gap-1 truncate font-semibold">
                          {booking.sync_status === "error" ? (
                            <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-red-500" aria-label="Google sync failed" />
                          ) : null}
                          <span className="truncate">{booking.customer_name ?? "Customer"}</span>
                        </div>
                        <div className="truncate text-[10px] opacity-80">
                          {preview
                            ? `${formatTime(preview.newStart, timezone)}–${formatTime(preview.newEnd, timezone)}`
                            : `${formatTime(booking.start_time, timezone)}–${formatTime(booking.end_time, timezone)}`}
                          {booking.service_name ? ` · ${booking.service_name}` : ""}
                        </div>
                        {booking.provider_name ? (
                          <div className="truncate text-[10px] opacity-70">{booking.provider_name}</div>
                        ) : null}
                      </div>
                    );
                  })}

                  {nowPosition &&
                  day === nowPosition.date &&
                  nowPosition.minutes >= firstHour * 60 &&
                  nowPosition.minutes <= lastHour * 60 ? (
                    <div
                      className="pointer-events-none absolute inset-x-0 z-30 border-t-2 border-red-500"
                      style={{ top: minutesToPx(nowPosition.minutes) }}
                    />
                  ) : null}
                </div>
              ))}
            </div>
          </div>
        </div>
      </div>

      {/* Confirm a dragged booking's new time */}
      <Dialog.Root
        open={pending !== null}
        onOpenChange={(open) => {
          if (!open && !saving) setPending(null);
        }}
      >
        <Dialog.Portal>
          <Dialog.Overlay className="fixed inset-0 z-40 bg-slate-900/30" />
          <Dialog.Content className="fixed left-1/2 top-1/2 z-50 w-[calc(100%-32px)] max-w-md -translate-x-1/2 -translate-y-1/2 rounded-lg bg-white p-5 shadow-lg">
            <Dialog.Title className="text-base font-semibold text-slate-900">
              Move this booking?
            </Dialog.Title>
            {pending ? (
              <div className="mt-3 space-y-2 text-sm text-slate-700">
                <p className="font-medium">
                  {pending.booking.customer_name ?? "Customer"}
                  {pending.booking.service_name ? ` · ${pending.booking.service_name}` : ""}
                </p>
                <p>
                  <span className="text-slate-500 line-through">
                    {formatDayAndTime(pending.booking.start_time, timezone)}
                  </span>
                  <br />
                  {formatDayAndTime(pending.newStart, timezone)} – {formatTime(pending.newEnd, timezone)}
                </p>
                {pending.booking.external_system === "google_calendar" ? (
                  <p className="text-slate-500">Its Google Calendar event moves too.</p>
                ) : null}
                <p className="text-slate-500">
                  {pending.booking.customer_phone
                    ? `We'll text ${pending.booking.customer_name ?? "the customer"} the new time.`
                    : "There's no phone number on file, so let the customer know the new time yourself."}
                </p>
                {pendingInPast ? (
                  <p className="text-red-700">That time has already passed. Pick a later time.</p>
                ) : null}
                {moveError ? <p className="text-red-700">{moveError}</p> : null}
              </div>
            ) : null}
            <div className="mt-5 flex justify-end gap-2">
              <Dialog.Close
                disabled={saving}
                className="rounded-md border border-slate-200 px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50"
              >
                Cancel
              </Dialog.Close>
              <button
                type="button"
                onClick={confirmMove}
                disabled={saving || pendingInPast}
                className="rounded-md bg-blue-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-50"
              >
                {saving ? "Moving…" : "Move booking"}
              </button>
            </div>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>

      {/* Read-only details for a Google Calendar event */}
      <Dialog.Root open={selectedEvent !== null} onOpenChange={(open) => !open && setSelectedEvent(null)}>
        <Dialog.Portal>
          <Dialog.Overlay className="fixed inset-0 z-40 bg-slate-900/30" />
          <Dialog.Content className="fixed left-1/2 top-1/2 z-50 w-[calc(100%-32px)] max-w-sm -translate-x-1/2 -translate-y-1/2 rounded-lg bg-white p-5 shadow-lg">
            {selectedEvent ? (
              <>
                <Dialog.Title className="text-base font-semibold text-slate-900">
                  {selectedEvent.title}
                </Dialog.Title>
                <div className="mt-2 space-y-2 text-sm text-slate-700">
                  <p>
                    {selectedEvent.all_day
                      ? `All day · ${new Date(selectedEvent.start).toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric", timeZone: timezone })}`
                      : `${formatDayAndTime(selectedEvent.start, timezone)} – ${formatTime(selectedEvent.end, timezone)}`}
                  </p>
                  <p className="text-slate-500">
                    {selectedEvent.busy
                      ? "Blocks this time, so the AI won't book customers into it."
                      : "Marked free, so the AI can still book customers into this time."}
                  </p>
                  <p className="text-slate-500">
                    From your Google Calendar. Avansa doesn&apos;t change your Google events; edit them in
                    Google.
                  </p>
                </div>
                <div className="mt-5 flex justify-end gap-2">
                  <Dialog.Close className="rounded-md border border-slate-200 px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50">
                    Close
                  </Dialog.Close>
                  {selectedEvent.html_link ? (
                    <a
                      href={selectedEvent.html_link}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="rounded-md bg-blue-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-blue-700"
                    >
                      Open in Google Calendar ↗
                    </a>
                  ) : null}
                </div>
              </>
            ) : null}
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </>
  );
}
