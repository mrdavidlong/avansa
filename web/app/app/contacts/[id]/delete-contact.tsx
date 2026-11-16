"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { api } from "@/lib/api";

/**
 * Delete a contact, for "please delete my information" requests. Two steps
 * (Delete, then Yes, delete) instead of a browser confirm dialog. Blocked
 * while they have an upcoming booking, which the server also enforces.
 */
export function DeleteContact({
  contactId,
  blockedByUpcomingBooking,
}: {
  contactId: string;
  blockedByUpcomingBooking: boolean;
}) {
  const router = useRouter();
  const [confirming, setConfirming] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function remove() {
    setDeleting(true);
    setError(null);
    try {
      await api.deleteContact(contactId);
      router.push("/contacts");
      router.refresh();
    } catch (err) {
      const text = err instanceof Error ? err.message : String(err);
      if (text.startsWith("API 403")) setError("Only the business owner can delete contacts.");
      else if (text.startsWith("API 409")) setError("They have an upcoming booking. Cancel it first.");
      else setError("Couldn't delete. Try again.");
      setDeleting(false);
    }
  }

  return (
    <div className="rounded-lg border border-slate-200 bg-white p-5 text-sm shadow-sm">
      <h2 className="font-semibold text-slate-900">Delete contact</h2>
      <p className="mt-1 text-slate-500">
        Removes this person with their conversations, requests and bookings. If they opted out of
        texts, that&apos;s kept so they&apos;re never texted by mistake.
      </p>
      {blockedByUpcomingBooking ? (
        <p className="mt-3 text-amber-800">Cancel their upcoming booking before deleting them.</p>
      ) : confirming ? (
        <div className="mt-3 flex gap-2">
          <button
            type="button"
            disabled={deleting}
            onClick={() => void remove()}
            className="rounded-md bg-red-600 px-3 py-1.5 font-medium text-white disabled:opacity-50"
          >
            {deleting ? "Deleting…" : "Yes, delete"}
          </button>
          <button
            type="button"
            onClick={() => setConfirming(false)}
            className="rounded-md border border-slate-200 px-3 py-1.5 font-medium text-slate-700"
          >
            Keep
          </button>
        </div>
      ) : (
        <button
          type="button"
          onClick={() => setConfirming(true)}
          className="mt-3 rounded-md border border-red-200 px-3 py-1.5 font-medium text-red-700 hover:bg-red-50"
        >
          Delete
        </button>
      )}
      {error ? <p className="mt-2 text-red-700">{error}</p> : null}
    </div>
  );
}
