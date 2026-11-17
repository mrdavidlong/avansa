"use client";

import { useState } from "react";
import { api, type ContactListParams } from "@/lib/api";

/**
 * "Export CSV" on the Contacts page: downloads every contact in the current
 * view (search, chip and sort as shown, all pages), for owners keeping a copy
 * or moving the list into other software. The server allows owners only.
 */
export function ExportContacts({
  filters,
  count,
}: {
  filters: Omit<ContactListParams, "limit" | "offset">;
  count: number; // contacts in the current view, for the button's tooltip
}) {
  const [exporting, setExporting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function download() {
    setExporting(true);
    setError(null);
    try {
      const blob = await api.exportContacts(filters);
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `contacts-${new Date().toLocaleDateString("en-CA")}.csv`; // en-CA gives YYYY-MM-DD
      link.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      const text = err instanceof Error ? err.message : String(err);
      setError(text.startsWith("API 403") ? "Only the business owner can export contacts." : "Couldn't export. Try again.");
    } finally {
      setExporting(false);
    }
  }

  return (
    <div className="flex flex-col items-end">
      <button
        type="button"
        onClick={download}
        disabled={exporting || count === 0}
        title={`Download the ${count.toLocaleString()} contact${count === 1 ? "" : "s"} in this view as a spreadsheet`}
        className="rounded-md border border-slate-200 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50"
      >
        {exporting ? "Exporting…" : "Export CSV"}
      </button>
      {error ? <p className="mt-1 text-xs text-red-700">{error}</p> : null}
    </div>
  );
}
