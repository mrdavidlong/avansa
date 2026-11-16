"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { api } from "@/lib/api";

/** "This is a real contact": un-hides someone the caller-type filter hid, for good. */
export function ConfirmRealContact({ contactId }: { contactId: string }) {
  const router = useRouter();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function confirm() {
    setSaving(true);
    setError(null);
    try {
      await api.confirmRealContact(contactId);
      router.refresh();
    } catch {
      setError("Couldn't save. Try again.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="flex items-center gap-2">
      <button
        type="button"
        disabled={saving}
        onClick={() => void confirm()}
        className="rounded-md bg-navy-950 px-3 py-1.5 font-medium text-white disabled:opacity-50"
      >
        {saving ? "Saving…" : "This is a real contact"}
      </button>
      {error ? <span className="text-red-700">{error}</span> : null}
    </div>
  );
}
