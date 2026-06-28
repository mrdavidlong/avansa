"use client";

import { useState } from "react";

/** Outcome of an invite attempt, returned by the server action so the
 *  client can show success / failure feedback instead of silently resetting. */
export type InviteResult =
  | {
      ok: true;
      email: string;
      viaStub: boolean;
      alreadyMember: boolean;
      alreadyRegistered: boolean;
      recoverySent: boolean;
    }
  | { ok: false; error: string };

/** Map a successful invite outcome to a single status line. Centralizing the
 *  precedence (already-member → already-registered → stub → sent) keeps the
 *  cases mutually exclusive without repeating negated guards per branch. */
function successMessage(
  r: Extract<InviteResult, { ok: true }>,
): { tone: string; text: string } {
  if (r.alreadyMember) {
    return {
      tone: "text-slate-600",
      text: `${r.email} is already an owner of this business — no new invite sent.`,
    };
  }
  if (r.alreadyRegistered) {
    return {
      tone: "text-slate-600",
      text: r.recoverySent
        ? `${r.email} already has an Avansa account — re-added as owner, and a password-reset link was emailed so they can set a new password and sign in.`
        : `${r.email} already has an Avansa account — re-added as owner. They sign in with their existing password (or use “Forgot password?”).`,
    };
  }
  if (r.viaStub) {
    return {
      tone: "text-amber-700",
      text: `Owner created for ${r.email}, but no email was sent — Supabase isn’t configured.`,
    };
  }
  return { tone: "text-emerald-700", text: `Invitation sent to ${r.email}.` };
}

export function InviteOwnerForm({
  businessId,
  action,
}: {
  businessId: string;
  action: (formData: FormData) => Promise<InviteResult>;
}) {
  const [submitting, setSubmitting] = useState(false);
  const [result, setResult] = useState<InviteResult | null>(null);

  const success = result?.ok === true ? successMessage(result) : null;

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

      {success && <p className={`text-xs ${success.tone}`}>{success.text}</p>}
      {result?.ok === false && (
        <p className="text-xs text-red-600">{result.error}</p>
      )}
    </div>
  );
}
