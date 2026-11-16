/**
 * Unit tests for the calendar's date and layout math. Run with `pnpm test`
 * (Node's built-in runner; Node 22.18+ strips the TypeScript types itself).
 */
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import {
  addDays,
  isIsoDate,
  layoutDay,
  snapMinutes,
  spanOnDay,
  startOfWeek,
  visibleHours,
  zonedPosition,
  zonedTimeToUtc,
} from "./calendar-layout.ts";

const PACIFIC = "America/Los_Angeles";

describe("zonedPosition: an instant's local date and minutes since midnight", () => {
  const cases: [string, string, string, { date: string; minutes: number }][] = [
    ["afternoon in winter (UTC-8)", "2026-11-16T22:30:00Z", PACIFIC, { date: "2026-11-16", minutes: 14 * 60 + 30 }],
    ["UTC evening is still the previous local day", "2026-11-17T03:00:00Z", PACIFIC, { date: "2026-11-16", minutes: 19 * 60 }],
    ["local midnight is minute 0, not 1440", "2026-11-17T08:00:00Z", PACIFIC, { date: "2026-11-17", minutes: 0 }],
    ["summer time (UTC-7)", "2026-07-01T17:00:00Z", PACIFIC, { date: "2026-07-01", minutes: 10 * 60 }],
  ];
  for (const [name, instant, tz, expected] of cases) {
    test(name, () => assert.deepEqual(zonedPosition(instant, tz), expected));
  }
});

describe("zonedTimeToUtc: a local wall-clock time back to its UTC instant", () => {
  const cases: [string, string, number, string][] = [
    ["winter 9am Pacific is 17:00Z", "2026-11-16", 9 * 60, "2026-11-16T17:00:00.000Z"],
    ["summer 9am Pacific is 16:00Z", "2026-07-01", 9 * 60, "2026-07-01T16:00:00.000Z"],
    ["minute 1440 is the next local midnight", "2026-11-16", 1440, "2026-11-17T08:00:00.000Z"],
    ["midnight on the fall-back day is still PDT", "2026-11-01", 0, "2026-11-01T07:00:00.000Z"],
    ["noon on the fall-back day is PST", "2026-11-01", 12 * 60, "2026-11-01T20:00:00.000Z"],
    ["noon on the spring-forward day is PDT", "2026-03-08", 12 * 60, "2026-03-08T19:00:00.000Z"],
  ];
  for (const [name, date, minutes, expected] of cases) {
    test(name, () => assert.equal(zonedTimeToUtc(date, minutes, PACIFIC).toISOString(), expected));
  }
});

describe("addDays and startOfWeek: plain calendar math", () => {
  const addCases: [string, string, number, string][] = [
    ["forward across a month end", "2026-11-29", 3, "2026-12-02"],
    ["back across a year start", "2027-01-02", -3, "2026-12-30"],
    ["zero days is the same day", "2026-11-16", 0, "2026-11-16"],
  ];
  for (const [name, date, days, expected] of addCases) {
    test(`addDays ${name}`, () => assert.equal(addDays(date, days), expected));
  }
  const weekCases: [string, string, string][] = [
    ["a Monday is its own week start", "2026-11-16", "2026-11-16"],
    ["a Wednesday goes back to Monday", "2026-11-18", "2026-11-16"],
    ["a Sunday ends the week, so goes back six days", "2026-11-22", "2026-11-16"],
  ];
  for (const [name, date, expected] of weekCases) {
    test(`startOfWeek: ${name}`, () => assert.equal(startOfWeek(date), expected));
  }
});

describe("isIsoDate: only real YYYY-MM-DD days pass", () => {
  const cases: [string, string | undefined, boolean][] = [
    ["a real day", "2026-11-16", true],
    ["a leap day in a leap year", "2028-02-29", true],
    ["February 30th", "2026-02-30", false],
    ["wrong format", "11/16/2026", false],
    ["missing", undefined, false],
    ["empty", "", false],
  ];
  for (const [name, value, expected] of cases) {
    test(name, () => assert.equal(isIsoDate(value), expected));
  }
});

describe("spanOnDay: the slice of an item that falls on one local day", () => {
  test("an item inside the day keeps its own minutes", () => {
    assert.deepEqual(
      spanOnDay("2026-11-16T17:00:00Z", "2026-11-16T18:30:00Z", "2026-11-16", PACIFIC),
      { startMin: 9 * 60, endMin: 10 * 60 + 30 },
    );
  });
  test("an overnight item is clipped at midnight on both days", () => {
    // 10pm Monday to 2am Tuesday, Pacific.
    const start = "2026-11-17T06:00:00Z";
    const end = "2026-11-17T10:00:00Z";
    assert.deepEqual(spanOnDay(start, end, "2026-11-16", PACIFIC), { startMin: 22 * 60, endMin: 1440 });
    assert.deepEqual(spanOnDay(start, end, "2026-11-17", PACIFIC), { startMin: 0, endMin: 2 * 60 });
  });
  test("an item on another day has no span", () => {
    assert.equal(spanOnDay("2026-11-18T17:00:00Z", "2026-11-18T18:00:00Z", "2026-11-16", PACIFIC), null);
  });
  test("an item ending exactly at midnight doesn't spill onto the next day", () => {
    assert.equal(spanOnDay("2026-11-17T07:00:00Z", "2026-11-17T08:00:00Z", "2026-11-17", PACIFIC), null);
  });
  test("an all-day event covers the whole day", () => {
    assert.deepEqual(
      spanOnDay("2026-11-16T08:00:00Z", "2026-11-17T08:00:00Z", "2026-11-16", PACIFIC),
      { startMin: 0, endMin: 1440 },
    );
  });
});

describe("layoutDay: overlapping items share the column side by side", () => {
  /** Placements as {id: [lane, laneCount]} for easy comparison. */
  const lanes = (items: [string, number, number][]) =>
    Object.fromEntries(
      layoutDay(items.map(([id, startMin, endMin]) => ({ id, startMin, endMin }))).map((p) => [
        p.id,
        [p.lane, p.laneCount],
      ]),
    );

  const cases: [string, [string, number, number][], Record<string, [number, number]>][] = [
    ["no items", [], {}],
    ["a lone item is full width", [["a", 540, 600]], { a: [0, 1] }],
    ["two overlapping items split in half", [["a", 540, 600], ["b", 570, 630]], { a: [0, 2], b: [1, 2] }],
    ["back-to-back items don't overlap", [["a", 540, 600], ["b", 600, 660]], { a: [0, 1], b: [0, 1] }],
    [
      "a chain shares lanes: c reuses a's lane once a has ended",
      [["a", 540, 600], ["b", 570, 690], ["c", 630, 720]],
      { a: [0, 2], b: [1, 2], c: [0, 2] },
    ],
    [
      "separate groups get their own widths",
      [["a", 540, 600], ["b", 540, 600], ["c", 720, 780]],
      { a: [0, 2], b: [1, 2], c: [0, 1] },
    ],
    [
      "input order doesn't matter",
      [["b", 570, 630], ["a", 540, 600]],
      { a: [0, 2], b: [1, 2] },
    ],
  ];
  for (const [name, items, expected] of cases) {
    test(name, () => assert.deepEqual(lanes(items), expected));
  }
});

describe("snapMinutes and visibleHours", () => {
  const snapCases: [number, number][] = [
    [0, 0],
    [7, 0],
    [8, 15],
    [-8, -15],
    [52, 45],
  ];
  for (const [minutes, expected] of snapCases) {
    test(`snapMinutes(${minutes}, 15) is ${expected}`, () => assert.equal(snapMinutes(minutes, 15), expected));
  }
  test("visibleHours keeps the default range when everything fits", () => {
    assert.deepEqual(visibleHours([{ startMin: 600, endMin: 660 }], 7, 19), [7, 19]);
  });
  test("visibleHours widens for an early start and a late end, rounding outward", () => {
    assert.deepEqual(
      visibleHours([{ startMin: 5 * 60 + 30, endMin: 6 * 60 }, { startMin: 20 * 60, endMin: 21 * 60 + 15 }], 7, 19),
      [5, 22],
    );
  });
  test("visibleHours caps at midnight for an item running to the end of the day", () => {
    assert.deepEqual(visibleHours([{ startMin: 0, endMin: 1440 }], 7, 19), [0, 24]);
  });
});
