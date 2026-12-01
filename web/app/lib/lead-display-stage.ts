/**
 * The stage a lead shows on the Leads page, worked out the same way the
 * Contacts page works out a contact's stage (api/app/services/contacts.py,
 * `_stage_expression`), so the two pages never disagree about one request.
 *
 * Why it isn't just `lead.stage`: cancellations happen in several places (the
 * AI, the dashboard, Google Calendar sync) and none of them write the lead
 * back, so a lead whose bookings were all cancelled still says "booked" in the
 * database. And "new" / "qualified" are both just an open request to an owner.
 */
import type { BookingStatus, ContactStage, LeadStage } from "./api.ts";

// Bookings that still count as the job happening.
const LIVE_BOOKING_STATUSES: ReadonlySet<BookingStatus> = new Set(["scheduled", "completed"]);

/**
 * Work out the stage to show for one lead.
 *
 * Args:
 *   leadStage: The lead's stored stage.
 *   bookingStatuses: The status of every booking on this lead, any order,
 *     cancelled ones included. Empty when it never had a booking.
 *
 * Returns:
 *   One of the Contacts stages except "contacted" (a lead always asked for
 *   service): Completed beats everything, then the owner's Lost / Quoted,
 *   then Booked unless every booking was cancelled or a no-show (then Lead).
 */
export function leadDisplayStage(
  leadStage: LeadStage,
  bookingStatuses: readonly BookingStatus[],
): Exclude<ContactStage, "contacted"> {
  if (leadStage === "completed" || bookingStatuses.includes("completed")) return "completed";
  if (leadStage === "lost") return "lost";
  if (leadStage === "quoted") return "quoted";
  if (leadStage === "booked") {
    const allCancelled =
      bookingStatuses.length > 0 && !bookingStatuses.some((status) => LIVE_BOOKING_STATUSES.has(status));
    return allCancelled ? "lead" : "booked";
  }
  return "lead";
}
