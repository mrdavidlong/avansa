"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { api } from "@/lib/api";

/** conversations.state_json.email: threading details and the AI's pending answer. */
export interface EmailState {
  address?: string | null; // the customer's email address
  subject?: string | null; // the subject of their latest email
  draft?: string | null; // the AI's answer waiting to be sent
  send_error?: string | null; // why an automatic send failed, if it did
}

/**
 * The AI's drafted answer on an email conversation: edit it, send it, or
 * discard it. While "approve AI email replies" is on (the default), every
 * answer waits here. The owner can turn approval off from this card once
 * they trust the AI's emails.
 */
export function EmailDraft({ conversationId, emailState }: { conversationId: string; emailState: EmailState | null }) {
  const router = useRouter();
  const [body, setBody] = useState(emailState?.draft ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [needsApproval, setNeedsApproval] = useState<boolean | null>(null);

  useEffect(() => {
    api
      .getEmailSettings()
      .then((settings) => setNeedsApproval(settings.replies_need_approval))
      .catch(() => setNeedsApproval(null));
  }, []);

  async function send() {
    setBusy(true);
    setError(null);
    try {
      await api.sendEmailDraft(conversationId, body);
      router.refresh();
    } catch (err) {
      const text = err instanceof Error ? err.message : String(err);
      const match = text.match(/"detail":"([^"]+)"/);
      setError(match ? match[1] : "The email didn't go out. Try again.");
    } finally {
      setBusy(false);
    }
  }

  async function discard() {
    setBusy(true);
    try {
      await api.discardEmailDraft(conversationId);
      router.refresh();
    } finally {
      setBusy(false);
    }
  }

  async function toggleApproval(next: boolean) {
    try {
      const settings = await api.updateEmailSettings(next);
      setNeedsApproval(settings.replies_need_approval);
    } catch {
      setError("Only the business owner can change this.");
    }
  }

  return (
    <div className="space-y-2 rounded-md border border-emerald-200 bg-emerald-50/40 p-3 text-sm">
      <div className="text-xs text-slate-600">
        Email with {emailState?.address ?? "the customer"}
        {emailState?.subject ? ` · "${emailState.subject}"` : ""}
      </div>
      {emailState?.draft ? (
        <>
          <div className="font-medium text-slate-900">
            The AI drafted this reply{emailState.send_error ? " (it couldn't be sent automatically)" : ""}:
          </div>
          <textarea
            value={body}
            onChange={(event) => setBody(event.target.value)}
            rows={8}
            className="w-full rounded-md border border-slate-200 bg-white p-2"
          />
          <div className="flex gap-2">
            <button
              type="button"
              disabled={busy || !body.trim()}
              onClick={() => void send()}
              className="rounded-md bg-slate-900 px-3 py-1.5 font-medium text-white disabled:opacity-50"
            >
              {busy ? "Sending…" : "Send reply"}
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => void discard()}
              className="rounded-md border border-slate-200 bg-white px-3 py-1.5 font-medium text-slate-700"
            >
              Discard
            </button>
          </div>
        </>
      ) : (
        <div className="text-slate-600">No reply waiting.</div>
      )}
      {needsApproval !== null ? (
        <label className="flex items-center gap-2 text-xs text-slate-600">
          <input
            type="checkbox"
            checked={needsApproval}
            onChange={(event) => void toggleApproval(event.target.checked)}
          />
          Review the AI&apos;s email replies before they&apos;re sent
        </label>
      ) : null}
      {error ? <p className="text-xs text-red-700">{error}</p> : null}
    </div>
  );
}
