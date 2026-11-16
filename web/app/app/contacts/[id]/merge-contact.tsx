"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { api, type ContactDetail, type ContactRow } from "@/lib/api";
import { formatPhone } from "../contact-format";

type MergeField = "name" | "phone" | "email" | "address";

const MERGE_FIELDS: { key: MergeField; label: string }[] = [
  { key: "name", label: "Name" },
  { key: "phone", label: "Phone" },
  { key: "email", label: "Email" },
  { key: "address", label: "Address" },
];

function shown(key: MergeField, value: string | null): string {
  if (!value) return "empty";
  return key === "phone" ? formatPhone(value) : value;
}

/**
 * Merge a duplicate into this contact: find the other one, pick each
 * differing field side by side, merge. Their conversations, requests and
 * bookings move here and the other contact is deleted. Owner only (the
 * server refuses staff).
 */
export function MergeContact({ contact }: { contact: ContactDetail }) {
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<ContactRow[]>([]);
  const [other, setOther] = useState<ContactRow | null>(null);
  const [takeFromOther, setTakeFromOther] = useState<Set<MergeField>>(new Set());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function search() {
    setError(null);
    try {
      const list = await api.listContacts({ q: query, limit: 10 });
      setResults(list.contacts.filter((row) => row.id !== contact.id));
    } catch {
      setError("Couldn't search. Try again.");
    }
  }

  async function merge() {
    if (!other) return;
    setBusy(true);
    setError(null);
    try {
      await api.mergeContact(contact.id, other.id, Array.from(takeFromOther));
      setOpen(false);
      setOther(null);
      router.refresh();
    } catch (err) {
      const text = err instanceof Error ? err.message : String(err);
      setError(text.startsWith("API 403") ? "Only the business owner can merge contacts." : "Couldn't merge. Try again.");
    } finally {
      setBusy(false);
    }
  }

  const differing = other
    ? MERGE_FIELDS.filter(({ key }) => (contact[key] ?? null) !== (other[key] ?? null))
    : [];
  const phoneDropped =
    other && contact.phone && other.phone && contact.phone !== other.phone
      ? takeFromOther.has("phone")
        ? contact.phone
        : other.phone
      : null;

  return (
    <div className="rounded-lg border border-slate-200 bg-white p-5 text-sm shadow-sm">
      <h2 className="font-semibold text-slate-900">Merge a duplicate</h2>
      <p className="mt-1 text-slate-500">
        Same person listed twice? Merge the other one into this contact.
      </p>
      {!open ? (
        <button
          type="button"
          onClick={() => setOpen(true)}
          className="mt-3 rounded-md border border-slate-200 px-3 py-1.5 font-medium text-slate-700 hover:bg-slate-50"
        >
          Find duplicate
        </button>
      ) : other === null ? (
        <div className="mt-3 space-y-2">
          <form
            className="flex gap-2"
            onSubmit={(event) => {
              event.preventDefault();
              void search();
            }}
          >
            <input
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="Name, phone or email"
              className="w-full rounded-md border border-slate-200 px-2 py-1.5"
            />
            <button type="submit" className="rounded-md border border-slate-200 px-3 py-1.5 font-medium text-slate-700">
              Search
            </button>
          </form>
          <ul className="space-y-1">
            {results.map((row) => (
              <li key={row.id}>
                <button
                  type="button"
                  onClick={() => {
                    setOther(row);
                    setTakeFromOther(new Set());
                  }}
                  className="w-full rounded-md px-2 py-1 text-left hover:bg-slate-50"
                >
                  {row.name || "No name"} · {formatPhone(row.phone) || row.email || "no phone"}
                </button>
              </li>
            ))}
          </ul>
        </div>
      ) : (
        <div className="mt-3 space-y-3">
          {differing.length === 0 ? (
            <p className="text-slate-600">Their details match; only their history moves over.</p>
          ) : (
            differing.map(({ key, label }) => (
              <fieldset key={key} className="space-y-1">
                <legend className="text-xs text-slate-500">{label}</legend>
                <label className="flex items-center gap-2">
                  <input
                    type="radio"
                    checked={!takeFromOther.has(key)}
                    onChange={() => {
                      const next = new Set(takeFromOther);
                      next.delete(key);
                      setTakeFromOther(next);
                    }}
                  />
                  {shown(key, contact[key])}
                </label>
                <label className="flex items-center gap-2">
                  <input
                    type="radio"
                    checked={takeFromOther.has(key)}
                    onChange={() => setTakeFromOther(new Set(takeFromOther).add(key))}
                  />
                  {shown(key, other[key])}
                </label>
              </fieldset>
            ))
          )}
          {phoneDropped ? (
            <p className="rounded-md bg-amber-50 p-2 text-xs text-amber-800">
              Calls from {formatPhone(phoneDropped)} won&apos;t be matched to this contact after merging.
            </p>
          ) : null}
          <div className="flex gap-2">
            <button
              type="button"
              disabled={busy}
              onClick={() => void merge()}
              className="rounded-md bg-navy-950 px-3 py-1.5 font-medium text-white disabled:opacity-50"
            >
              {busy ? "Merging…" : `Merge ${other.name || "them"} into this contact`}
            </button>
            <button
              type="button"
              onClick={() => setOther(null)}
              className="rounded-md border border-slate-200 px-3 py-1.5 font-medium text-slate-700"
            >
              Back
            </button>
          </div>
        </div>
      )}
      {error ? <p className="mt-2 text-red-700">{error}</p> : null}
    </div>
  );
}
