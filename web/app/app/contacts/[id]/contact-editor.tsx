"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { api, type ContactDetail, type ContactUpdate } from "@/lib/api";
import { formatPhone } from "../contact-format";

type Field = "name" | "phone" | "email" | "address";

const FIELDS: { key: Field; label: string; type: string }[] = [
  { key: "name", label: "Name", type: "text" },
  { key: "phone", label: "Phone", type: "tel" },
  { key: "email", label: "Email", type: "email" },
  { key: "address", label: "Address", type: "text" },
];

/** Turn an API error ("API 422: {...detail...}") into the sentence the owner sees. */
function errorMessage(err: unknown): string {
  const text = err instanceof Error ? err.message : String(err);
  const json = text.replace(/^API \d+:\s*/, "");
  try {
    const detail = JSON.parse(json).detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail) && detail[0]?.msg) return String(detail[0].msg);
  } catch {
    // Not JSON: fall through to the raw text.
  }
  return json || "Couldn't save. Try again.";
}

/**
 * The contact's details, viewable and editable in place. Only changed fields
 * are sent, so an edit to the name never rewrites the phone. Changing the
 * phone shows why it matters before saving: future calls are matched by
 * number, and an opt-out stays with the old one.
 */
export function ContactEditor({ contact }: { contact: ContactDetail }) {
  const router = useRouter();
  const original: Record<Field, string> = {
    name: contact.name ?? "",
    phone: formatPhone(contact.phone),
    email: contact.email ?? "",
    address: contact.address ?? "",
  };
  const [editing, setEditing] = useState(false);
  const [values, setValues] = useState<Record<Field, string>>(original);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const phoneChanged = values.phone.trim() !== original.phone && Boolean(contact.phone);

  async function save() {
    const update: ContactUpdate = {};
    for (const { key } of FIELDS) {
      const value = values[key].trim();
      if (value !== original[key]) update[key] = value || null;
    }
    if (Object.keys(update).length === 0) {
      setEditing(false);
      return;
    }
    setSaving(true);
    setError(null);
    try {
      await api.updateContact(contact.id, update);
      setEditing(false);
      router.refresh();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  }

  if (!editing) {
    return (
      <div className="space-y-3 text-sm">
        <dl className="space-y-2">
          {FIELDS.map(({ key, label }) => (
            <div key={key}>
              <dt className="text-xs text-slate-500">{label}</dt>
              <dd className="text-slate-900">{original[key] || "—"}</dd>
            </div>
          ))}
        </dl>
        <button
          type="button"
          onClick={() => setEditing(true)}
          className="rounded-md border border-slate-200 px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50"
        >
          Edit
        </button>
      </div>
    );
  }

  return (
    <form
      className="space-y-3 text-sm"
      onSubmit={(event) => {
        event.preventDefault();
        void save();
      }}
    >
      {FIELDS.map(({ key, label, type }) => (
        <label key={key} className="block">
          <span className="text-xs text-slate-500">{label}</span>
          <input
            type={type}
            value={values[key]}
            onChange={(event) => setValues({ ...values, [key]: event.target.value })}
            className="mt-1 w-full rounded-md border border-slate-200 px-3 py-1.5"
          />
        </label>
      ))}
      {phoneChanged ? (
        <p className="rounded-md bg-amber-50 p-2 text-xs text-amber-800">
          Future calls and texts from {original.phone} won&apos;t be matched to this contact. If they
          opted out of texts, that stays with the old number.
        </p>
      ) : null}
      {error ? <p className="text-xs text-red-700">{error}</p> : null}
      <div className="flex gap-2">
        <button
          type="submit"
          disabled={saving}
          className="rounded-md bg-navy-950 px-3 py-1.5 font-medium text-white disabled:opacity-50"
        >
          {saving ? "Saving…" : "Save"}
        </button>
        <button
          type="button"
          onClick={() => {
            setValues(original);
            setError(null);
            setEditing(false);
          }}
          className="rounded-md border border-slate-200 px-3 py-1.5 font-medium text-slate-700"
        >
          Cancel
        </button>
      </div>
    </form>
  );
}
