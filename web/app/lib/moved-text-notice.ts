/**
 * What the owner sees after moving or cancelling a booking: whether the
 * customer was texted about it. The API reports the outcome on
 * `customer_text_status` (app.services.booking_notifications); this turns it
 * into one sentence. Shared by the Calendar's drag-to-move and the booking
 * page's edit form (time change or status set to Cancelled).
 */

/** Which change the customer was (or wasn't) texted about. */
export type BookingChange = "moved" | "cancelled";

/** A notice to show, and whether it's good news ("ok") or needs the owner to act ("warn"). */
export interface MovedTextNotice {
  tone: "ok" | "warn";
  text: string;
}

/**
 * The notice for one move or cancellation.
 *
 * @param status `customer_text_status` from the response, or null/undefined
 *   when the request wasn't a move or cancellation.
 * @param customerName The booking's customer name, or null when unknown.
 * @param change What the owner did; defaults to "moved".
 * @returns The notice, or null when there's nothing to say: no text status,
 *   nothing changed ("unchanged": same start, or already cancelled), or the
 *   time is already past ("in_past"), which is a record fix rather than news
 *   to the customer.
 */
export function movedTextNotice(
  status: string | null | undefined,
  customerName: string | null,
  change: BookingChange = "moved",
): MovedTextNotice | null {
  const name = customerName?.trim();
  // The name, or "the customer" mid-sentence and "The customer" to open one.
  const who = name || "the customer";
  const whoAtStart = name || "The customer";
  // What the text was about, e.g. "Texted Sam the new time." / "...that it's cancelled."
  const news = change === "cancelled" ? "that it's cancelled" : "the new time";
  const tellThem =
    change === "cancelled" ? "Let them know it's cancelled yourself." : "Let them know the new time yourself.";
  switch (status) {
    case null:
    case undefined:
    case "unchanged":
    case "in_past":
      return null;
    case "sent":
      return { tone: "ok", text: `Texted ${who} ${news}.` };
    case "opted_out":
      return { tone: "warn", text: `${whoAtStart} opted out of texts. ${tellThem}` };
    case "no_phone":
      return { tone: "warn", text: `There's no phone number on file for ${who}. ${tellThem}` };
    case "skipped_no_creds":
      return { tone: "warn", text: `Texting isn't set up, so ${who} wasn't texted. ${tellThem}` };
    default:
      // invalid_number, error, or a status added later: the text didn't go out.
      return { tone: "warn", text: `Couldn't text ${who} ${news}. ${tellThem}` };
  }
}
