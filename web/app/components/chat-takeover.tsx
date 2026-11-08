"use client";

// The Inbox's web chat controls: take over (the AI goes quiet), reply, hand
// back. PRD §10's "human takeover with one click" and "owner quick-reply";
// docs/plans/escalation.md, Phase 2b. While someone is in the chat, the page
// refreshes every few seconds so the customer's new messages show up.

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { api } from "@/lib/api";

// How often the page refreshes while a person is in the chat.
const REFRESH_INTERVAL_MS = 3000;
// A widget that checked in this recently counts as "customer is on the page"
// (matches VISITOR_ONLINE_WINDOW in api/app/services/takeover.py).
const ONLINE_WINDOW_MS = 30_000;

export function ChatTakeover({
  conversationId,
  takenOverBy,
  visitorSeenAt,
}: {
  conversationId: string;
  takenOverBy: string | null;
  visitorSeenAt: string | null;
}) {
  const router = useRouter();
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const online =
    visitorSeenAt !== null && Date.now() - new Date(visitorSeenAt).getTime() <= ONLINE_WINDOW_MS;

  useEffect(() => {
    if (!takenOverBy) return;
    const timer = setInterval(() => router.refresh(), REFRESH_INTERVAL_MS);
    return () => clearInterval(timer);
  }, [takenOverBy, router]);

  async function run(action: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await action();
      router.refresh();
    } catch (e) {
      const raw = e instanceof Error ? e.message : String(e);
      try {
        setError(JSON.parse(raw.replace(/^API \d+:\s*/, "")).detail ?? raw);
      } catch {
        setError(raw);
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="rounded-lg border border-slate-200 bg-white p-3 text-sm">
      <div className="flex items-center justify-between gap-3">
        <span className="text-slate-700">
          {takenOverBy ? (
            <>
              <span className="font-medium">{takenOverBy}</span> is in the chat. The AI is paused.
            </>
          ) : (
            "The AI is answering this chat."
          )}{" "}
          <span className={online ? "text-emerald-700" : "text-slate-400"}>
            {online ? "Customer is on the page." : "Customer has left the page."}
          </span>
        </span>
        {takenOverBy ? (
          <button
            className="shrink-0 rounded-md border border-slate-200 px-3 py-1.5 text-xs font-medium hover:bg-slate-50"
            disabled={busy}
            onClick={() => run(() => api.handBackChat(conversationId))}
          >
            Hand back to AI
          </button>
        ) : (
          <button
            className="shrink-0 rounded-md bg-slate-900 px-3 py-1.5 text-xs font-medium text-white disabled:opacity-50"
            disabled={busy}
            onClick={() => run(() => api.takeOverChat(conversationId))}
          >
            Take over
          </button>
        )}
      </div>
      <form
        className="mt-2 flex gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          const body = draft.trim();
          if (!body) return;
          void run(async () => {
            await api.replyToChat(conversationId, body);
            setDraft("");
          });
        }}
      >
        <input
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder="Reply to the customer (takes over the chat)…"
          className="flex-1 rounded-md border border-slate-200 px-3 py-2 text-sm"
        />
        <button
          type="submit"
          disabled={busy || !draft.trim()}
          className="rounded-md bg-slate-900 px-3 py-2 text-xs font-medium text-white disabled:opacity-50"
        >
          Send
        </button>
      </form>
      {error && <p className="mt-2 text-xs text-red-700">{error}</p>}
    </div>
  );
}
