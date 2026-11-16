/**
 * Pure date and layout math for the dashboard calendar (/calendar).
 *
 * Everything runs in the business's timezone, never the browser's or the
 * server's: Vercel renders in UTC and owners travel (lesson L10). Dates are
 * plain "YYYY-MM-DD" strings for a business-local day, and times within a day
 * are minutes since local midnight (0..1440).
 *
 * No imports, so `node --test` can run the tests in calendar-layout.test.ts
 * without a bundler.
 */

export const MINUTES_PER_DAY = 24 * 60;

/** Where a timestamp falls in a timezone: its local date and minutes since local midnight. */
export interface ZonedPosition {
  date: string; // "YYYY-MM-DD" in the timezone
  minutes: number; // minutes since local midnight, 0..1439
}

/** Local date and minutes-since-midnight of an instant (ISO string or Date) in `tz`. */
export function zonedPosition(instant: string | Date, tz: string): ZonedPosition {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: tz,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  })
    .formatToParts(new Date(instant))
    .reduce<Record<string, string>>((acc, part) => {
      acc[part.type] = part.value;
      return acc;
    }, {});
  // Some engines report midnight as hour "24" with hour12:false.
  const hour = parts.hour === "24" ? 0 : Number(parts.hour);
  return {
    date: `${parts.year}-${parts.month}-${parts.day}`,
    minutes: hour * 60 + Number(parts.minute),
  };
}

/**
 * The UTC instant of a wall-clock time in `tz`.
 *
 * Approach: read the wall clock as if it were UTC, see what that instant
 * shows in `tz`, and shift by the difference (the zone's offset). A second
 * pass corrects the offset when the first guess landed across a DST change.
 *
 * Args:
 *   date: "YYYY-MM-DD" local day.
 *   minutes: minutes since local midnight; may exceed a day (1440 = next midnight).
 *   tz: IANA timezone, e.g. "America/Los_Angeles".
 */
export function zonedTimeToUtc(date: string, minutes: number, tz: string): Date {
  const wallAsUtc = Date.parse(`${date}T00:00:00Z`) + minutes * 60_000;
  let guess = wallAsUtc;
  for (let pass = 0; pass < 2; pass++) {
    const shown = zonedPosition(new Date(guess), tz);
    const shownAsUtc = Date.parse(`${shown.date}T00:00:00Z`) + shown.minutes * 60_000;
    guess += wallAsUtc - shownAsUtc;
  }
  return new Date(guess);
}

/** `date` shifted by `days` (negative goes back). Pure calendar math, no timezone. */
export function addDays(date: string, days: number): string {
  const shifted = new Date(Date.parse(`${date}T00:00:00Z`) + days * 86_400_000);
  return shifted.toISOString().slice(0, 10);
}

/** The Monday on or before `date` (weeks run Monday to Sunday). */
export function startOfWeek(date: string): string {
  const weekday = new Date(`${date}T00:00:00Z`).getUTCDay(); // 0 = Sunday
  return addDays(date, -((weekday + 6) % 7));
}

/** True for a well-formed "YYYY-MM-DD" that names a real day. */
export function isIsoDate(value: string | undefined): value is string {
  if (!value || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  return new Date(`${value}T00:00:00Z`).toISOString().slice(0, 10) === value;
}

/** An item's span within one day column, in minutes since that day's local midnight. */
export interface DaySpan {
  startMin: number; // 0 when the item began on an earlier day
  endMin: number; // 1440 when the item runs past midnight
}

/**
 * The part of [start, end) that falls on local day `date`, or null if none.
 *
 * Multi-day items (an overnight job) are clipped so each day column draws
 * only its own slice.
 */
export function spanOnDay(start: string, end: string, date: string, tz: string): DaySpan | null {
  const dayStart = zonedTimeToUtc(date, 0, tz).getTime();
  const dayEnd = zonedTimeToUtc(addDays(date, 1), 0, tz).getTime();
  const itemStart = Date.parse(start);
  const itemEnd = Date.parse(end);
  if (itemEnd <= dayStart || itemStart >= dayEnd) return null;
  const startPos = zonedPosition(new Date(itemStart), tz);
  const endPos = zonedPosition(new Date(itemEnd), tz);
  return {
    startMin: itemStart <= dayStart ? 0 : startPos.minutes,
    endMin: itemEnd >= dayEnd ? MINUTES_PER_DAY : endPos.minutes,
  };
}

/** An item to place in a day column; `id` comes back on its placement. */
export interface LayoutInput {
  id: string;
  startMin: number;
  endMin: number;
}

/** Where to draw an item: lane `lane` of `laneCount` equal-width side-by-side lanes. */
export interface Placement {
  id: string;
  lane: number; // 0-based, left to right
  laneCount: number; // lanes in its overlap group (1 = full width)
}

/**
 * Side-by-side placement for overlapping items in one day column.
 *
 * Approach: sort by start, then sweep. Items that overlap (directly or
 * through a chain) form a group; each item takes the first lane whose last
 * item has ended, and every item in a group shares the group's lane count so
 * widths line up. Touching items (one ends as the next starts) don't overlap.
 */
export function layoutDay(items: LayoutInput[]): Placement[] {
  const sorted = [...items].sort((a, b) => a.startMin - b.startMin || b.endMin - a.endMin);
  const placements: Placement[] = [];
  let group: Placement[] = [];
  let laneEnds: number[] = []; // end minute of the last item in each lane
  let groupEnd = -Infinity; // latest end among the current group's items

  const closeGroup = () => {
    for (const placement of group) placement.laneCount = laneEnds.length;
    placements.push(...group);
    group = [];
    laneEnds = [];
    groupEnd = -Infinity;
  };

  for (const item of sorted) {
    if (group.length > 0 && item.startMin >= groupEnd) closeGroup();
    let lane = laneEnds.findIndex((laneEnd) => laneEnd <= item.startMin);
    if (lane === -1) {
      lane = laneEnds.length;
      laneEnds.push(item.endMin);
    } else {
      laneEnds[lane] = item.endMin;
    }
    group.push({ id: item.id, lane, laneCount: 0 });
    groupEnd = Math.max(groupEnd, item.endMin);
  }
  if (group.length > 0) closeGroup();
  return placements;
}

/** `minutes` rounded to the nearest multiple of `step` (e.g. 15-minute drag snapping). */
export function snapMinutes(minutes: number, step: number): number {
  return Math.round(minutes / step) * step;
}

/**
 * The hours the time grid shows: business-ish hours by default, widened to fit
 * every item so an early or late booking is never cut off.
 *
 * Args:
 *   spans: every item's span on the visible days.
 *   defaultStartHour, defaultEndHour: the range to show when items fit inside it.
 * Returns:
 *   [firstHour, lastHour) as whole hours, 0..24.
 */
export function visibleHours(
  spans: DaySpan[],
  defaultStartHour: number,
  defaultEndHour: number,
): [number, number] {
  let first = defaultStartHour;
  let last = defaultEndHour;
  for (const span of spans) {
    first = Math.min(first, Math.floor(span.startMin / 60));
    last = Math.max(last, Math.ceil(span.endMin / 60));
  }
  return [Math.max(0, first), Math.min(24, last)];
}
