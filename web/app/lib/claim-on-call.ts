/**
 * Whether tapping "Call <name>" on the claim page should also claim the
 * request. The alert page's main action is calling the customer back; someone
 * who calls and forgets "I'll take it" would leave the request unclaimed, so
 * the rest of the team keeps getting alerted and might call too. Calling
 * claims it, but only while nobody has it yet: if it's already yours there's
 * nothing to record, and if a teammate has it (or it's closed) we don't touch
 * the claim, the call just goes ahead.
 *
 * @param status The claim page's status: "open" (nobody has it), "claimed", or "closed".
 * @returns True when the tap should send the claim before opening the dialer.
 */
export function shouldClaimOnCall(status: "open" | "claimed" | "closed"): boolean {
  return status === "open";
}
