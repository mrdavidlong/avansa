"use client";

import { useState } from "react";

/** Outcome of a release attempt, returned by the server action so the row can
 *  show what happened instead of silently refreshing. */
export type ReleasePhoneResult =
  | { ok: true; releasedNumber: string | null }
  | { ok: false; error: string };

/**
 * "Release" control for a business's AI phone line on the admin page.
 *
 * Two clicks on purpose: a released number goes back to Twilio's pool and can
 * be bought by anyone, so it can't be reliably got back. The business keeps
 * web chat and everything else; the owner can get a new number from Settings.
 */
export function ReleasePhoneButton({
  businessId,
  phoneNumber,
  action,
}: {
  businessId: string;
  phoneNumber: string;
  action: (formData: FormData) => Promise<ReleasePhoneResult>;
}) {
  const [confirming, setConfirming] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [result, setResult] = useState<ReleasePhoneResult | null>(null);

  if (result?.ok) {
    return (
      <p className="text-xs text-emerald-700">
        {result.releasedNumber ? `Released ${result.releasedNumber}.` : "No line to release."}
      </p>
    );
  }

  return (
    <div className="space-y-1.5">
      {confirming ? (
        <form
          action={async (fd) => {
            setSubmitting(true);
            try {
              setResult(await action(fd));
            } catch {
              setResult({ ok: false, error: "Couldn't release the number." });
            } finally {
              setSubmitting(false);
              setConfirming(false);
            }
          }}
          className="flex flex-col gap-1.5"
        >
          <input type="hidden" name="business_id" value={businessId} />
          <p className="text-xs text-amber-800">
            Release {phoneNumber}? Calls stop now and the number can&apos;t be got back.
            Web chat keeps working.
          </p>
          <div className="flex gap-2">
            <button
              type="submit"
              disabled={submitting}
              className="rounded-md bg-red-600 px-3 py-1.5 text-xs font-medium text-white shadow-sm hover:bg-red-700 disabled:opacity-60"
            >
              {submitting ? "Releasing…" : "Yes, release"}
            </button>
            <button
              type="button"
              disabled={submitting}
              onClick={() => setConfirming(false)}
              className="rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 shadow-sm hover:bg-slate-50 disabled:opacity-60"
            >
              Cancel
            </button>
          </div>
        </form>
      ) : (
        <button
          type="button"
          onClick={() => {
            setResult(null);
            setConfirming(true);
          }}
          className="rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 shadow-sm hover:bg-slate-50"
        >
          Release
        </button>
      )}
      {result?.ok === false && <p className="text-xs text-red-600">{result.error}</p>}
    </div>
  );
}
