/**
 * Unit tests for the notice shown after the owner moves a booking. Run with
 * `pnpm test`.
 */
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { movedTextNotice } from "./moved-text-notice.ts";

describe("movedTextNotice", () => {
  // Each case: the API's customer_text_status, the customer name, and the expected notice.
  const cases: {
    name: string;
    status: string | null | undefined;
    customer: string | null;
    expected: { tone: "ok" | "warn"; text: string } | null;
  }[] = [
    { name: "sent: good news naming the customer", status: "sent", customer: "Sam", expected: { tone: "ok", text: "Texted Sam the new time." } },
    { name: "test mode: says why and asks the owner to tell them", status: "suppressed_test_mode", customer: "Sam", expected: { tone: "warn", text: "Texts to customers are in test mode, so Sam wasn't texted. Let them know the new time yourself." } },
    { name: "opted out", status: "opted_out", customer: "Sam", expected: { tone: "warn", text: "Sam opted out of texts. Let them know the new time yourself." } },
    { name: "no phone on file", status: "no_phone", customer: "Sam", expected: { tone: "warn", text: "There's no phone number on file for Sam. Let them know the new time yourself." } },
    { name: "Twilio not configured", status: "skipped_no_creds", customer: "Sam", expected: { tone: "warn", text: "Texting isn't set up, so Sam wasn't texted. Let them know the new time yourself." } },
    { name: "send error falls back to a generic warning", status: "error", customer: "Sam", expected: { tone: "warn", text: "Couldn't text Sam the new time. Let them know the new time yourself." } },
    { name: "unknown future status is treated as not sent", status: "something_new", customer: "Sam", expected: { tone: "warn", text: "Couldn't text Sam the new time. Let them know the new time yourself." } },
    { name: "no name mid-sentence: 'the customer'", status: "sent", customer: null, expected: { tone: "ok", text: "Texted the customer the new time." } },
    { name: "blank name opening a sentence: 'The customer'", status: "opted_out", customer: "  ", expected: { tone: "warn", text: "The customer opted out of texts. Let them know the new time yourself." } },
    { name: "not a move (null): nothing", status: null, customer: "Sam", expected: null },
    { name: "not a move (missing): nothing", status: undefined, customer: "Sam", expected: null },
    { name: "start unchanged: nothing", status: "unchanged", customer: "Sam", expected: null },
    { name: "moved into the past: nothing", status: "in_past", customer: "Sam", expected: null },
  ];
  for (const c of cases) {
    test(c.name, () => {
      assert.deepEqual(movedTextNotice(c.status, c.customer), c.expected);
    });
  }
});
