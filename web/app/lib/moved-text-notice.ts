/**
 * What the owner sees after moving a booking: whether the customer was texted
 * the new time. The API reports the outcome on `customer_text_status`
 * (app.services.booking_notifications); this turns it into one sentence.
 * Shared by the Calendar's drag-to-move and the booking page's time edit.
 */

/** A notice to show, and whether it's good news ("ok") or needs the owner to act ("warn"). */
export interface MovedTextNotice {
  tone: "ok" | "warn";
  text: string;
}

/**
 * The notice for one move.
 *
 * @param status `customer_text_status` from the move's response, or null/undefined
 *   when the request wasn't a move.
 * @param customerName The booking's customer name, or null when unknown.
 * @returns The notice, or null when there's nothing to say: not a move, the start
 *   didn't change ("unchanged"), or the new time is already past ("in_past"),
 *   which is a record fix rather than a real move.
 */
export function movedTextNotice(
  status: string | null | undefined,
  customerName: string | null,
): MovedTextNotice | null {
  const name = customerName?.trim();
  // The name, or "the customer" mid-sentence and "The customer" to open one.
  const who = name || "the customer";
  const whoAtStart = name || "The customer";
  const tellThem = "Let them know the new time yourself.";
  switch (status) {
    case null:
    case undefined:
    case "unchanged":
    case "in_past":
      return null;
    case "sent":
      return { tone: "ok", text: `Texted ${who} the new time.` };
    case "suppressed_test_mode":
      return {
        tone: "warn",
        text: `Texts to customers are in test mode, so ${who} wasn't texted. ${tellThem}`,
      };
    case "opted_out":
      return { tone: "warn", text: `${whoAtStart} opted out of texts. ${tellThem}` };
    case "no_phone":
      return { tone: "warn", text: `There's no phone number on file for ${who}. ${tellThem}` };
    case "skipped_no_creds":
      return { tone: "warn", text: `Texting isn't set up, so ${who} wasn't texted. ${tellThem}` };
    default:
      // invalid_number, error, or a status added later: the text didn't go out.
      return { tone: "warn", text: `Couldn't text ${who} the new time. ${tellThem}` };
  }
}
