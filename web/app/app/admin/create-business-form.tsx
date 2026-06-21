"use client";

import { useState } from "react";

const VERTICALS = ["hvac", "med_spa", "legal", "dental", "massage", "other"];
const PLANS = ["pilot", "starter", "standard", "pro"];

export function CreateBusinessForm({
  action,
}: {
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
      className="grid grid-cols-1 gap-3 md:grid-cols-2"
    >
      <label className="text-xs font-medium text-slate-700">
        Name
        <input
          type="text"
          name="name"
          required
          placeholder="e.g. Glow Med Spa"
          className="mt-1 block w-full rounded-md border border-slate-300 px-3 py-2 text-sm shadow-sm focus:border-brand focus:outline-none focus:ring-1 focus:ring-brand"
        />
      </label>

      <label className="text-xs font-medium text-slate-700">
        Vertical
        <select
          name="vertical"
          required
          className="mt-1 block w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm shadow-sm focus:border-brand focus:outline-none focus:ring-1 focus:ring-brand"
        >
          {VERTICALS.map((v) => (
            <option key={v} value={v}>
              {v}
            </option>
          ))}
        </select>
      </label>

      <label className="text-xs font-medium text-slate-700">
        Timezone
        <input
          type="text"
          name="timezone"
          defaultValue="America/Los_Angeles"
          className="mt-1 block w-full rounded-md border border-slate-300 px-3 py-2 text-sm shadow-sm focus:border-brand focus:outline-none focus:ring-1 focus:ring-brand"
        />
      </label>

      <label className="text-xs font-medium text-slate-700">
        Business phone (E.164)
        <input
          type="tel"
          name="business_phone"
          placeholder="+14255550100"
          className="mt-1 block w-full rounded-md border border-slate-300 px-3 py-2 text-sm shadow-sm focus:border-brand focus:outline-none focus:ring-1 focus:ring-brand"
        />
      </label>

      <label className="text-xs font-medium text-slate-700">
        Plan
        <select
          name="plan"
          defaultValue="pilot"
          className="mt-1 block w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm shadow-sm focus:border-brand focus:outline-none focus:ring-1 focus:ring-brand"
        >
          {PLANS.map((p) => (
            <option key={p} value={p}>
              {p}
            </option>
          ))}
        </select>
      </label>

      <div className="flex items-end">
        <button
          type="submit"
          disabled={submitting}
          className="rounded-md bg-brand px-4 py-2 text-sm font-semibold text-white shadow-sm hover:bg-brand-dark disabled:opacity-60"
        >
          {submitting ? "Creating…" : "Create business"}
        </button>
      </div>
    </form>
  );
}
