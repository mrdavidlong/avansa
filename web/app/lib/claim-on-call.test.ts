/**
 * Unit tests for whether "Call <name>" on the claim page also claims the request. Run with
 * `pnpm test`.
 */
import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { shouldClaimOnCall } from "./claim-on-call.ts";

describe("shouldClaimOnCall", () => {
  // Each case: the claim page's status, and whether tapping Call should claim it.
  const cases: { name: string; status: "open" | "claimed" | "closed"; expected: boolean }[] = [
    { name: "nobody has it yet: calling claims it", status: "open", expected: true },
    { name: "already claimed (by you or a teammate): leave the claim alone", status: "claimed", expected: false },
    { name: "closed or expired: nothing to claim", status: "closed", expected: false },
  ];
  for (const { name, status, expected } of cases) {
    test(name, () => {
      assert.equal(shouldClaimOnCall(status), expected);
    });
  }
});
