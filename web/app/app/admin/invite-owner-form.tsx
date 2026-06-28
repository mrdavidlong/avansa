"use client";

import { useState } from "react";

/** Outcome of an invite attempt, returned by the server action so the
 *  client can show success / failure feedback instead of silently resetting. */
export type InviteResult =
  | { ok: true; email: string; viaStub: boolean; alreadyMember: boolean }
  | { ok: false; error: string };

export function InviteOwnerForm({
  businessId,
  action,
}: {
  businessId: string;
  action: (formData: FormData) => Promise<InviteResult>;
}) {
  const [submitting, setSubmitting] = useState(false);
  const [result, setResult] = useState<InviteResult | null>(null);

  return (
    <div className="space-y-1.5">
      <form
        action={async (fd) => {
          setSubmitting(true);
          setResult(null);
          try {
            setResult(await action(fd));
          } catch {
            setResult({ ok: false, error: "Couldn't send the invite." });
          } finally {
            setSubmitting(false);
          }
        }}
        className="flex items-center gap-2"
      >
        <input type="hidden" name="business_id" value={businessId} />
        <input
          type="email"
          name="email"
          required
          placeholder="owner@business.com"
          className="block w-56 rounded-md border border-slate-300 px-2.5 py-1.5 text-xs shadow-sm focus:border-brand focus:outline-none focus:ring-1 focus:ring-brand"
        />
        <button
          type="submit"
          disabled={submitting}
          className="rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 shadow-sm hover:bg-slate-50 disabled:opacity-60"
        >
          {submitting ? "Inviting…" : "Invite"}
        </button>
      </form>

      {result?.ok === true && result.alreadyMember && (
        <p className="text-xs text-slate-600">
          {result.email} is already an owner of this business — no new invite
          sent.
        </p>
      )}
      {result?.ok === true && !result.alreadyMember && result.viaStub && (
        <p className="text-xs text-amber-700">
          Owner created for {result.email}, but no email was sent — Supabase
          isn&apos;t configured.
        </p>
      )}
      {result?.ok === true && !result.alreadyMember && !result.viaStub && (
        <p className="text-xs text-emerald-700">
          Invitation sent to {result.email}.
        </p>
      )}
      {result?.ok === false && (
        <p className="text-xs text-red-600">{result.error}</p>
      )}
    </div>
  );
}
