/**
 * Unit tests for the stage the Leads page shows, which must match the Contacts
 * page's rule. Run with `pnpm test`.
 */
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import type { BookingStatus, ContactStage, LeadStage } from "./api.ts";
import { leadDisplayStage } from "./lead-display-stage.ts";

describe("leadDisplayStage", () => {
  // Each case: the lead's stored stage, its bookings' statuses, and the pill the page shows.
  const cases: { name: string; stage: LeadStage; bookings: BookingStatus[]; expected: ContactStage }[] = [
    { name: "new request, no booking: Lead", stage: "new", bookings: [], expected: "lead" },
    { name: "legacy 'qualified' is still just an open request: Lead", stage: "qualified", bookings: [], expected: "lead" },
    { name: "AI booked a slot that's still on: Booked", stage: "booked", bookings: ["scheduled"], expected: "booked" },
    { name: "owner tapped Booked with no calendar booking: Booked", stage: "booked", bookings: [], expected: "booked" },
    { name: "only booking was cancelled: back to Lead", stage: "booked", bookings: ["cancelled"], expected: "lead" },
    { name: "cancelled and a no-show: back to Lead", stage: "booked", bookings: ["cancelled", "no_show"], expected: "lead" },
    { name: "cancelled then rebooked: Booked", stage: "booked", bookings: ["cancelled", "scheduled"], expected: "booked" },
    { name: "booking marked completed on an open lead: Completed", stage: "new", bookings: ["completed"], expected: "completed" },
    { name: "owner marked Completed, job was off-calendar: Completed", stage: "completed", bookings: [], expected: "completed" },
    { name: "owner marked Lost after a cancellation: Lost", stage: "lost", bookings: ["cancelled"], expected: "lost" },
    { name: "owner marked Quoted: Quoted", stage: "quoted", bookings: [], expected: "quoted" },
    { name: "a completed booking beats a Lost tap, as on Contacts: Completed", stage: "lost", bookings: ["completed"], expected: "completed" },
  ];
  for (const { name, stage, bookings, expected } of cases) {
    test(name, () => {
      assert.equal(leadDisplayStage(stage, bookings), expected);
    });
  }
});
