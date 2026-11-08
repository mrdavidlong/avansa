"use client";

// The claim page, opened from the "Take it:" link in an escalation alert
// (docs/plans/escalation.md, "Claiming"). No login: the token in the URL is
// the authorization (api/app/api/v1/claims.py). Built for a phone, because
// that's where people open it, often at night.

import { useEffect, useState } from "react";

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
  result?: "claimed" | "already_yours" | "taken" | "closed";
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
                    {view.you}, take it so the rest of the team knows not to call too.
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

            {view.recent_messages.length > 0 && (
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
