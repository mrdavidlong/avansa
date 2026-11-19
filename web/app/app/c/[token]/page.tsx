"use client";

// The claim page, opened from the "Take it:" link in an escalation alert
// (docs/plans/escalation.md, "Claiming"). No login: the token in the URL is
// the authorization (api/app/api/v1/claims.py). Built for a phone, because
// that's where people open it, often at night.

import { useEffect, useRef, useState } from "react";

import { shouldClaimOnCall } from "@/lib/claim-on-call";

const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000";

// Mirrors app.schemas.ClaimView / ClaimResponse.
interface ClaimView {
  business_name: string;
  status: "open" | "claimed" | "closed"; // closed: handled, or the link expired
  you: string; // who this link was sent to
  claimed_by: string | null;
  claimed_by_you: boolean;
  customer_name: string | null;
  customer_phone: string | null; // E.164
  reason: string | null;
  emergency: boolean;
  channel: string | null; // phone | chat
  recent_messages: { sender_type: string; body: string; created_at: string | null }[];
  inbox_url: string | null;
  customer_in_chat: boolean; // their chat widget checked in within the last 30s
  taken_over_by: string | null; // who is in the chat with them
  in_chat_you: boolean;
  result?: "claimed" | "already_yours" | "taken" | "closed";
}

// One chat message (app.schemas.ChatPolledMessage).
interface ChatMessage {
  id: string;
  sender_type: string;
  sender_name: string | null;
  body: string;
}

// How often the open chat checks for the customer's new messages.
const POLL_INTERVAL_MS = 3000;

/** The live chat, once this person has joined: everything said, a reply box, and "Hand back to AI". */
function LiveChat({ token, onLeft }: { token: string; onLeft: (view: ClaimView) => void }) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const cursor = useRef<string | null>(null);
  const seen = useRef<Set<string>>(new Set());
  const listRef = useRef<HTMLUListElement>(null);
  const base = `${API_BASE}/api/v1/claims/${encodeURIComponent(token)}`;

  // Keep the newest message in view, like any chat.
  useEffect(() => {
    listRef.current?.scrollTo({ top: listRef.current.scrollHeight, behavior: "smooth" });
  }, [messages]);

  useEffect(() => {
    let cancelled = false;
    async function check() {
      const query = cursor.current ? `?after=${encodeURIComponent(cursor.current)}` : "";
      try {
        const res = await fetch(`${base}/messages${query}`, { cache: "no-store" });
        if (!res.ok || cancelled) return;
        const data = (await res.json()) as { messages: ChatMessage[]; server_time: string };
        cursor.current = data.server_time;
        const fresh = data.messages.filter((m) => !seen.current.has(m.id));
        fresh.forEach((m) => seen.current.add(m.id));
        if (fresh.length) setMessages((prev) => [...prev, ...fresh]);
      } catch {
        // Retried on the next tick.
      }
    }
    void check();
    const timer = setInterval(check, POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [base]);

  async function send() {
    const body = draft.trim();
    if (!body) return;
    setBusy(true);
    setError(null);
    try {
      const res = await fetch(`${base}/messages`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ body }),
      });
      if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail ?? "Couldn't send.");
      const sent = (await res.json()) as ChatMessage;
      seen.current.add(sent.id);
      setMessages((prev) => [...prev, sent]);
      setDraft("");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function handBack() {
    setBusy(true);
    try {
      const res = await fetch(`${base}/hand-back`, { method: "POST" });
      if (res.ok) onLeft(await res.json());
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="rounded-lg bg-white p-5 shadow-sm">
      <h2 className="text-sm font-semibold text-slate-700">You&apos;re in the chat. The AI is paused.</h2>
      <ul ref={listRef} className="mt-3 flex max-h-80 flex-col gap-2 overflow-y-auto">
        {messages.map((m) => (
          <li
            key={m.id}
            className={`max-w-[85%] rounded-lg px-3 py-2 text-sm ${
              m.sender_type === "customer" ? "self-start bg-slate-100" : "self-end bg-emerald-50"
            }`}
          >
            <span className="block text-xs text-slate-500">
              {m.sender_type === "customer" ? "Customer" : m.sender_name ?? "AI"}
            </span>
            {m.body}
          </li>
        ))}
      </ul>
      <div className="mt-3 flex gap-2">
        <input
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && !busy && send()}
          placeholder="Type a reply…"
          className="flex-1 rounded-lg border border-slate-200 px-3 py-2 text-base"
        />
        <button
          onClick={send}
          disabled={busy || !draft.trim()}
          className="rounded-lg bg-slate-900 px-4 text-sm font-semibold text-white disabled:opacity-50"
        >
          Send
        </button>
      </div>
      {error && <p className="mt-2 text-xs text-red-700">{error}</p>}
      <button onClick={handBack} disabled={busy} className="mt-3 text-sm text-slate-600 underline">
        Hand back to AI
      </button>
    </div>
  );
}

// "+12065550100" -> "(206) 555-0100"; other formats are shown as they are.
function formatPhone(phone: string): string {
  const match = phone.match(/^\+1(\d{3})(\d{3})(\d{4})$/);
  return match ? `(${match[1]}) ${match[2]}-${match[3]}` : phone;
}

const SENDER_LABEL: Record<string, string> = { customer: "Customer", ai: "AI", owner: "Team" };

export default function ClaimPage({ params }: { params: { token: string } }) {
  const [view, setView] = useState<ClaimView | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [claiming, setClaiming] = useState(false);

  useEffect(() => {
    fetch(`${API_BASE}/api/v1/claims/${encodeURIComponent(params.token)}`, { cache: "no-store" })
      .then(async (res) => {
        if (res.status === 404) throw new Error("This link isn't valid.");
        if (!res.ok) throw new Error("Couldn't load this request. Try again in a moment.");
        setView(await res.json());
      })
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, [params.token]);

  async function joinChat() {
    setClaiming(true);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/v1/claims/${encodeURIComponent(params.token)}/join`, {
        method: "POST",
      });
      if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail ?? "Couldn't join.");
      setView(await res.json());
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setClaiming(false);
    }
  }

  async function takeIt() {
    setClaiming(true);
    setError(null);
    try {
      const res = await fetch(
        `${API_BASE}/api/v1/claims/${encodeURIComponent(params.token)}/claim`,
        { method: "POST" },
      );
      if (!res.ok) throw new Error("Couldn't claim it. Try again in a moment.");
      setView(await res.json());
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setClaiming(false);
    }
  }

  // Tapping "Call <name>" claims the request on the way to the dialer, so
  // someone who calls and forgets "I'll take it" still stops the team being
  // re-alerted. The tel: link opens the dialer straight away (waiting for the
  // request first could get the dialer blocked); keepalive lets the request
  // finish even if the phone leaves the page for the call.
  function claimOnCall() {
    if (!view || !shouldClaimOnCall(view.status)) return;
    const notClaimed = "Couldn't mark this as yours. Tap \"I'll take it\" so the team knows.";
    fetch(`${API_BASE}/api/v1/claims/${encodeURIComponent(params.token)}/claim`, {
      method: "POST",
      keepalive: true,
    })
      .then(async (res) => {
        if (!res.ok) throw new Error(notClaimed);
        setView(await res.json());
      })
      .catch(() => setError(notClaimed));
  }

  return (
    <main className="min-h-screen bg-slate-50 px-4 py-6">
      <div className="mx-auto flex max-w-md flex-col gap-4">
        <p className="text-sm font-semibold text-slate-500">{view?.business_name ?? "Avansa"}</p>

        {error && <div className="rounded-lg bg-red-50 p-4 text-sm text-red-800">{error}</div>}
        {!view && !error && <p className="text-sm text-slate-500">Loading…</p>}

        {view?.status === "closed" && (
          <div className="rounded-lg bg-white p-5 shadow-sm">
            <h1 className="text-lg font-semibold text-slate-900">This request is closed</h1>
            <p className="mt-1 text-sm text-slate-600">
              {view.claimed_by
                ? `${view.claimed_by} handled it.`
                : "It was handled, or this link expired."}{" "}
              There&apos;s nothing to do.
            </p>
          </div>
        )}

        {view && view.status !== "closed" && (
          <>
            <div className="rounded-lg bg-white p-5 shadow-sm">
              {view.emergency && (
                <span className="mb-2 inline-block rounded bg-red-600 px-2 py-0.5 text-xs font-bold text-white">
                  EMERGENCY
                </span>
              )}
              <h1 className="text-xl font-semibold text-slate-900">
                {view.customer_name ?? "A customer"} needs a callback
              </h1>
              {view.reason && <p className="mt-1 text-sm text-slate-700">{view.reason}</p>}
              {view.customer_phone ? (
                <a
                  href={`tel:${view.customer_phone}`}
                  onClick={claimOnCall}
                  className="mt-4 block rounded-lg bg-emerald-600 py-3 text-center text-base font-semibold text-white"
                >
                  Call {view.customer_name?.split(" ")[0] ?? "them"} ·{" "}
                  {formatPhone(view.customer_phone)}
                </a>
              ) : (
                <p className="mt-4 text-sm text-amber-700">
                  No callback number on file. Check the conversation for details.
                </p>
              )}
            </div>

            <div className="rounded-lg bg-white p-5 shadow-sm">
              {view.status === "open" && (
                <>
                  <p className="text-sm text-slate-600">
                    {view.customer_phone
                      ? `${view.you}, calling them takes it for you, so the rest of the team doesn't call too. Handling it another way? Take it here.`
                      : `${view.you}, take it so the rest of the team knows not to call too.`}
                  </p>
                  <button
                    onClick={takeIt}
                    disabled={claiming}
                    className="mt-3 w-full rounded-lg bg-slate-900 py-3 text-base font-semibold text-white disabled:opacity-50"
                  >
                    {claiming ? "Claiming…" : "I'll take it"}
                  </button>
                </>
              )}
              {view.status === "claimed" && view.claimed_by_you && (
                <p className="text-base font-semibold text-emerald-700">
                  It&apos;s yours. The team has been told you&apos;re handling it.
                </p>
              )}
              {view.status === "claimed" && !view.claimed_by_you && (
                <p className="text-base font-semibold text-slate-800">
                  {view.claimed_by} is already handling this. No need to call.
                </p>
              )}
            </div>

            {view.channel === "chat" && view.in_chat_you && (
              <LiveChat token={params.token} onLeft={setView} />
            )}
            {view.channel === "chat" &&
              !view.in_chat_you &&
              view.taken_over_by === null &&
              view.customer_in_chat &&
              (view.status === "open" || view.claimed_by_you) && (
                <button
                  onClick={joinChat}
                  disabled={claiming}
                  className="rounded-lg bg-emerald-600 py-3 text-base font-semibold text-white disabled:opacity-50"
                >
                  Reply in chat (they&apos;re on the page now)
                </button>
              )}
            {view.channel === "chat" && view.taken_over_by && !view.in_chat_you && (
              <p className="text-sm text-slate-600">{view.taken_over_by} is in the chat with them.</p>
            )}
            {view.channel === "chat" && !view.customer_in_chat && !view.in_chat_you && (
              <p className="text-sm text-slate-500">They&apos;ve left the chat, so call them instead.</p>
            )}

            {!view.in_chat_you && view.recent_messages.length > 0 && (
              <div className="rounded-lg bg-white p-5 shadow-sm">
                <h2 className="text-sm font-semibold text-slate-700">
                  Latest from the {view.channel === "chat" ? "chat" : "call"}
                </h2>
                <ul className="mt-2 flex flex-col gap-2">
                  {view.recent_messages.map((message, index) => (
                    <li key={index} className="text-sm">
                      <span className="font-medium text-slate-500">
                        {SENDER_LABEL[message.sender_type] ?? message.sender_type}:
                      </span>{" "}
                      <span className="text-slate-800">{message.body}</span>
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {view.inbox_url && (
              <a href={view.inbox_url} className="text-center text-sm text-slate-500 underline">
                Open the full conversation in Avansa (sign-in needed)
              </a>
            )}
          </>
        )}
      </div>
    </main>
  );
}
