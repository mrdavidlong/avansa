"use client";

import { useRef, useState } from "react";

const VERTICALS = ["hvac", "med_spa", "legal", "dental", "massage", "other"];
const PLANS = ["pilot", "starter", "standard", "pro"];

export function CreateBusinessForm({
  action,
}: {
  action: (formData: FormData) => Promise<void>;
}) {
  const [submitting, setSubmitting] = useState(false);
  const [created, setCreated] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const formRef = useRef<HTMLFormElement>(null);

  return (
    <form
      ref={formRef}
      action={async (fd) => {
        setSubmitting(true);
        setError(null);
        setCreated(null);
        const name = String(fd.get("name") ?? "").trim();
        try {
          await action(fd);
          // Clear the inputs (reset restores the timezone/plan/vertical
          // defaults) and confirm the create.
          formRef.current?.reset();
          setCreated(name);
        } catch {
          setError("Couldn't create the business. Please try again.");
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

      <div className="flex items-center gap-3 md:items-end">
        <button
          type="submit"
          disabled={submitting}
          className="rounded-md bg-brand px-4 py-2 text-sm font-semibold text-white shadow-sm hover:bg-brand-dark disabled:opacity-60"
        >
          {submitting ? "Creating…" : "Create business"}
        </button>
        {created && (
          <span className="text-sm font-medium text-emerald-600">
            ✓ Created “{created}”
          </span>
        )}
        {error && <span className="text-sm font-medium text-rose-600">{error}</span>}
      </div>
    </form>
  );
}
