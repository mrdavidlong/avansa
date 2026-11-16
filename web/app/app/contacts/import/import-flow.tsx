"use client";

import { useState } from "react";
import Link from "next/link";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { api, type ContactImportResult, type ImportField, type ImportPreview } from "@/lib/api";
import { formatPhone } from "../contact-format";

// The contact fields a column can feed, in the order the owner sees them.
const FIELD_LABELS: { key: ImportField; label: string }[] = [
  { key: "name", label: "Full name" },
  { key: "first_name", label: "First name" },
  { key: "last_name", label: "Last name" },
  { key: "phone", label: "Phone" },
  { key: "email", label: "Email" },
  { key: "address", label: "Address" },
  { key: "last_service_date", label: "Last service date" },
];

/** "1 contact", "3 contacts". */
function plural(count: number, noun: string): string {
  return `${count} ${noun}${count === 1 ? "" : "s"}`;
}

/** Turn an API error ("API 422: {...detail...}") into the sentence the owner sees. */
function errorMessage(err: unknown): string {
  const text = err instanceof Error ? err.message : String(err);
  if (text.startsWith("API 403")) return "Only the business owner can import contacts.";
  const json = text.replace(/^API \d+:\s*/, "");
  try {
    const detail = JSON.parse(json).detail;
    if (typeof detail === "string") return detail;
  } catch {
    // Not JSON: fall through.
  }
  return "Something went wrong. Try again.";
}

/**
 * Upload → check the columns and the preview → confirm → import. Nothing is
 * saved until the owner ticks the confirmation and clicks Import; the
 * preview runs the same matching the import will.
 */
export function ImportFlow() {
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<ImportPreview | null>(null);
  const [mapping, setMapping] = useState<Record<string, string | null>>({});
  const [confirmed, setConfirmed] = useState(false);
  const [pastCustomers, setPastCustomers] = useState(true);
  const [addPossibleDuplicates, setAddPossibleDuplicates] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<ContactImportResult | null>(null);

  async function loadPreview(nextFile: File, nextMapping?: Record<string, string | null>) {
    setBusy(true);
    setError(null);
    try {
      const data = await api.previewContactImport(nextFile, nextMapping);
      setPreview(data);
      setMapping(data.mapping);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function runImport() {
    if (!file) return;
    setBusy(true);
    setError(null);
    try {
      setResult(await api.runContactImport(file, { mapping, pastCustomers, addPossibleDuplicates }));
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  if (result) {
    return (
      <Card>
        <CardContent className="space-y-3 p-6 text-sm">
          <p className="text-base font-semibold text-slate-900">Import done</p>
          <p className="text-slate-700">
            {plural(result.created_count, "contact")} added, {result.updated_count} matched (missing details filled
            in), {result.skipped_count} skipped.
          </p>
          <Link href="/contacts" className="inline-block rounded-md bg-navy-950 px-3 py-1.5 font-medium text-white">
            See contacts
          </Link>
        </CardContent>
      </Card>
    );
  }

  return (
    <div className="space-y-6">
      <Card>
        <CardHeader>
          <h2 className="text-sm font-semibold text-slate-900">1. Choose your file</h2>
        </CardHeader>
        <CardContent className="space-y-2 text-sm">
          <input
            type="file"
            accept=".csv,text/csv"
            onChange={(event) => {
              const chosen = event.target.files?.[0] ?? null;
              setFile(chosen);
              setPreview(null);
              setConfirmed(false);
              if (chosen) void loadPreview(chosen);
            }}
          />
          <p className="text-xs text-slate-500">
            A .csv file with a header row, up to 10,000 rows. Each person needs a phone number or an email.
          </p>
        </CardContent>
      </Card>

      {error ? <p className="text-sm text-red-700">{error}</p> : null}

      {preview && file ? (
        <>
          <Card>
            <CardHeader>
              <h2 className="text-sm font-semibold text-slate-900">2. Check the columns</h2>
            </CardHeader>
            <CardContent className="grid gap-3 text-sm sm:grid-cols-2">
              {FIELD_LABELS.map(({ key, label }) => (
                <label key={key} className="block">
                  <span className="text-xs text-slate-500">{label}</span>
                  <select
                    value={mapping[key] ?? ""}
                    onChange={(event) => {
                      const next = { ...mapping, [key]: event.target.value || null };
                      setMapping(next);
                      void loadPreview(file, next);
                    }}
                    className="mt-1 w-full rounded-md border border-slate-200 bg-white px-2 py-1.5"
                  >
                    <option value="">Not in my file</option>
                    {preview.headers.map((header) => (
                      <option key={header} value={header}>
                        {header}
                      </option>
                    ))}
                  </select>
                </label>
              ))}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <h2 className="text-sm font-semibold text-slate-900">3. What will happen</h2>
            </CardHeader>
            <CardContent className="space-y-4 text-sm">
              <ul className="space-y-1 text-slate-700">
                <li>
                  <strong>{preview.new_count}</strong> new {preview.new_count === 1 ? "contact" : "contacts"}
                </li>
                <li>
                  <strong>{preview.update_count}</strong> already here or listed twice (we&apos;ll only fill in missing
                  details)
                </li>
                <li>
                  <strong>{preview.possible_duplicate_count}</strong> share a phone number with someone else
                </li>
                <li>
                  <strong>{preview.skip_count}</strong> skipped (no usable phone or email)
                </li>
              </ul>

              {preview.possible_duplicate_count > 0 ? (
                <div className="space-y-2 rounded-md border border-slate-200 p-3">
                  <p className="text-slate-700">
                    These share a phone number with a contact who has a different name, often a household:
                  </p>
                  <ul className="max-h-48 space-y-1 overflow-y-auto text-xs text-slate-600">
                    {preview.possible_duplicates.map((row) => (
                      <li key={row.line}>
                        Line {row.line}: {row.name ?? "No name"} ({formatPhone(row.phone)}), same number as{" "}
                        {row.match_name ?? "an unnamed contact"}
                      </li>
                    ))}
                  </ul>
                  <label className="flex items-center gap-2">
                    <input
                      type="radio"
                      checked={addPossibleDuplicates}
                      onChange={() => setAddPossibleDuplicates(true)}
                    />
                    Add them as separate people
                  </label>
                  <label className="flex items-center gap-2">
                    <input
                      type="radio"
                      checked={!addPossibleDuplicates}
                      onChange={() => setAddPossibleDuplicates(false)}
                    />
                    Skip them
                  </label>
                </div>
              ) : null}

              {preview.skip_count > 0 ? (
                <details className="text-xs text-slate-600">
                  <summary className="cursor-pointer">See skipped rows</summary>
                  <ul className="mt-1 max-h-48 space-y-1 overflow-y-auto">
                    {preview.skipped.map((row) => (
                      <li key={row.line}>
                        Line {row.line}: {row.name ?? "No name"}, {row.note}
                      </li>
                    ))}
                  </ul>
                </details>
              ) : null}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <h2 className="text-sm font-semibold text-slate-900">4. Confirm and import</h2>
            </CardHeader>
            <CardContent className="space-y-3 text-sm">
              <label className="flex items-start gap-2">
                <input type="checkbox" checked={pastCustomers} onChange={(event) => setPastCustomers(event.target.checked)} />
                <span>Everyone in this file is a past customer (they get the Customer badge)</span>
              </label>
              <label className="flex items-start gap-2">
                <input type="checkbox" checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} />
                <span>{preview.confirmation_text}</span>
              </label>
              <button
                type="button"
                disabled={!confirmed || busy || preview.new_count + preview.update_count + preview.possible_duplicate_count === 0}
                onClick={() => void runImport()}
                className="rounded-md bg-navy-950 px-4 py-2 font-medium text-white disabled:opacity-50"
              >
                {busy ? "Working…" : "Import"}
              </button>
            </CardContent>
          </Card>
        </>
      ) : busy ? (
        <p className="text-sm text-slate-500">Reading your file…</p>
      ) : null}
    </div>
  );
}
