"use client";

import { useState } from "react";

export function InviteOwnerForm({
  businessId,
  action,
}: {
  businessId: string;
  action: (formData: FormData) => Promise<void>;
}) {
  const [submitting, setSubmitting] = useState(false);

  return (
    <form
      action={async (fd) => {
        setSubmitting(true);
        try {
          await action(fd);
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
  );
}
