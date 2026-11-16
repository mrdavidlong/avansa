import type { Route } from "next";
import Link from "next/link";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page-header";
import { type CalendarData } from "@/lib/api";
import { addDays, isIsoDate, startOfWeek, zonedPosition } from "@/lib/calendar-layout";
import { requireAuth } from "@/lib/require-auth";
import { serverApi } from "@/lib/server-api";
import { CalendarGrid } from "./calendar-grid";

type CalendarView = "week" | "day";

// Days each view shows, and how far the back/forward arrows jump.
const VIEW_DAYS: Record<CalendarView, number> = { week: 7, day: 1 };

/**
 * "/calendar?view=week&date=2026-11-16"-style link for a view and anchor day.
 * Typed as a Route because the app uses Next's typed routes; the path is
 * /calendar itself, only the query string varies.
 */
function calendarHref(view: CalendarView, date: string): Route {
  return `/calendar?view=${view}&date=${date}` as Route;
}

/**
 * Header label for the visible range, e.g. "Nov 16 – 22, 2026" or
 * "Mon, Nov 16, 2026". Dates are plain local days, so they're formatted as
 * UTC (no timezone shift can move them).
 */
function rangeLabel(firstDay: string, lastDay: string): string {
  const asDate = (day: string) => new Date(`${day}T12:00:00Z`);
  if (firstDay === lastDay) {
    return asDate(firstDay).toLocaleDateString("en-US", {
      weekday: "short",
      month: "short",
      day: "numeric",
      year: "numeric",
      timeZone: "UTC",
    });
  }
  // Built from parts: Intl renders a bare {day, year} pattern as "2026 (day: 22)".
  const monthDay = (day: string) =>
    asDate(day).toLocaleDateString("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
  const sameMonth = firstDay.slice(0, 7) === lastDay.slice(0, 7);
  const endLabel = sameMonth ? String(Number(lastDay.slice(8, 10))) : monthDay(lastDay);
  return `${monthDay(firstDay)} – ${endLabel}, ${lastDay.slice(0, 4)}`;
}

/**
 * Loads the calendar for the requested view. The business's timezone comes
 * first because "today" and the week's days are business-local, not the
 * server's (Vercel runs in UTC).
 *
 * Returns null when the API can't be reached; the page then says so instead
 * of drawing an empty calendar that looks real.
 */
async function loadCalendar(
  view: CalendarView,
  requestedDate: string | undefined,
): Promise<{ data: CalendarData; days: string[]; today: string } | null> {
  try {
    const sapi = await serverApi();
    const business = await sapi.getBusiness();
    const today = zonedPosition(new Date(), business.timezone).date;
    const anchor = isIsoDate(requestedDate) ? requestedDate : today;
    const firstDay = view === "week" ? startOfWeek(anchor) : anchor;
    const days = Array.from({ length: VIEW_DAYS[view] }, (_, i) => addDays(firstDay, i));
    const data = await sapi.getCalendar(days[0], days[days.length - 1]);
    return { data, days, today };
  } catch (err) {
    console.error("[calendar/page] failed to load calendar:", err);
    return null;
  }
}

export default async function CalendarPage({
  searchParams,
}: {
  searchParams?: Promise<{ view?: string; date?: string }>;
}) {
  requireAuth();
  const params = await searchParams;
  const view: CalendarView = params?.view === "day" ? "day" : "week";
  const loaded = await loadCalendar(view, params?.date);

  if (loaded === null) {
    return (
      <div>
        <PageHeader title="Calendar" />
        <Card>
          <CardContent className="p-6 text-sm text-red-700">
            Couldn&apos;t load the calendar. Refresh to try again.
          </CardContent>
        </Card>
      </div>
    );
  }

  const { data, days, today } = loaded;
  const firstDay = days[0];
  const lastDay = days[days.length - 1];
  const step = VIEW_DAYS[view];

  return (
    <div>
      <PageHeader
        title="Calendar"
        description="Your bookings, alongside the other events on your Google Calendar."
      />

      {data.google.status === "error" ? (
        <div className="mb-4 rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          {data.google.error}{" "}
          <Link href="/settings" className="font-medium underline">
            Open Settings
          </Link>
        </div>
      ) : null}

      <Card>
        <CardHeader>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              <Link
                href={calendarHref(view, today)}
                className="rounded-md border border-slate-200 px-3 py-1 text-sm font-medium text-slate-700 hover:bg-slate-50"
              >
                Today
              </Link>
              <Link
                href={calendarHref(view, addDays(firstDay, -step))}
                aria-label={`Previous ${view}`}
                className="rounded-md px-2 py-1 text-slate-500 hover:bg-slate-50 hover:text-slate-800"
              >
                ‹
              </Link>
              <Link
                href={calendarHref(view, addDays(firstDay, step))}
                aria-label={`Next ${view}`}
                className="rounded-md px-2 py-1 text-slate-500 hover:bg-slate-50 hover:text-slate-800"
              >
                ›
              </Link>
              <h2 className="text-sm font-semibold text-slate-900">{rangeLabel(firstDay, lastDay)}</h2>
            </div>
            <div className="inline-flex rounded-md border border-slate-200 bg-slate-50 p-1 text-sm">
              {(["day", "week"] as const).map((option) => (
                <Link
                  key={option}
                  href={calendarHref(option, firstDay)}
                  className={`rounded px-3 py-1 font-medium capitalize ${
                    view === option
                      ? "bg-white text-slate-900 shadow-sm"
                      : "text-slate-500 hover:text-slate-800"
                  }`}
                >
                  {option}
                </Link>
              ))}
            </div>
          </div>
          <Legend googleConnected={data.google.status === "ok"} />
        </CardHeader>
        <CardContent className="p-0">
          <CalendarGrid
            days={days}
            today={today}
            timezone={data.timezone}
            bookings={data.bookings}
            googleEvents={data.google.events}
          />
        </CardContent>
      </Card>

      {data.google.status === "not_connected" ? (
        <p className="mt-3 text-xs text-slate-500">
          Connect Google Calendar in{" "}
          <Link href="/settings" className="underline">
            Settings → Appointment Booking
          </Link>{" "}
          to see your other events here.
        </p>
      ) : null}
    </div>
  );
}

/** Key for the block styles; the Google entries only appear once Google is connected. */
function Legend({ googleConnected }: { googleConnected: boolean }) {
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 pt-2 text-xs text-slate-500">
      <span className="inline-flex items-center gap-1.5">
        <span className="h-3 w-3 rounded-sm border-l-4 border-blue-500 bg-blue-50" /> Booking (drag to
        move)
      </span>
      <span className="inline-flex items-center gap-1.5">
        <span className="h-3 w-3 rounded-sm border-l-4 border-emerald-500 bg-emerald-50" /> Completed
      </span>
      {googleConnected ? (
        <>
          <span className="inline-flex items-center gap-1.5">
            <span className="h-3 w-3 rounded-sm bg-slate-200" /> Google: busy
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="h-3 w-3 rounded-sm border border-dashed border-slate-300 bg-white" /> Google:
            free
          </span>
        </>
      ) : null}
    </div>
  );
}
