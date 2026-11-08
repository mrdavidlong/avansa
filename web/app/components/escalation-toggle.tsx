"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { api, type EscalationStatus, type EscalationTrigger } from "@/lib/api";

const TRIGGER_LABELS: Record<string, string> = {
  customer_requested: "Customer asked for a person",
  agent_judgment: "AI flagged this one",
  emergency: "Emergency",
};

/**
 * Bidirectional "Needs human" switch, backed by Conversation.escalation_status.
 * Shared across Inbox, Leads, and Bookings (list + detail) so the same
 * conversation shows the same state everywhere. `conversationId` is null
 * when a lead/booking has no conversation linked yet (rare in practice) —
 * the toggle renders disabled in that case, since there's nothing to PATCH.
 */
export function EscalationToggle({
  conversationId,
  status,
  trigger,
  reason,
  size = "md",
}: {
  conversationId: string | null | undefined;
  status: EscalationStatus | null | undefined;
  trigger?: EscalationTrigger | null;
  reason?: string | null;
  size?: "sm" | "md";
}) {
  const router = useRouter();
  const [optimisticStatus, setOptimisticStatus] = useState<EscalationStatus | null>(
    status ?? null
  );
  const [pending, setPending] = useState(false);
  const [error, setError] = useState(false);

  // Resync when the server gives us fresh data (e.g. after router.refresh()
  // from this or another toggle instance for the same conversation).
  useEffect(() => {
    setOptimisticStatus(status ?? null);
  }, [status]);

  const checked = optimisticStatus === "needs_review";
  const disabled = !conversationId || pending;

  async function toggle(e: React.MouseEvent) {
    e.stopPropagation();
    if (!conversationId) return;
    const next: EscalationStatus = checked ? "handled" : "needs_review";
    const previous = optimisticStatus;
    setOptimisticStatus(next);
    setError(false);
    setPending(true);
    try {
      await api.updateConversation(conversationId, { escalation_status: next });
      router.refresh();
    } catch {
      setOptimisticStatus(previous);
      setError(true);
    } finally {
      setPending(false);
    }
  }

  const triggerLabel = trigger ? (TRIGGER_LABELS[trigger] ?? "Flagged for follow-up") : "Flagged for follow-up";
  const tooltip = !conversationId
    ? "No conversation linked yet"
    : error
      ? "Couldn't update — try again"
      : checked
        ? [triggerLabel, reason].filter(Boolean).join("\n\n")
        : "Not flagged";

  const dims = size === "sm" ? "h-5 w-9" : "h-6 w-11";
  const knobDims = size === "sm" ? "h-4 w-4" : "h-5 w-5";
  const translate = size === "sm" ? "translate-x-4" : "translate-x-5";

  return (
    <div className="inline-flex items-center gap-2" title={tooltip}>
      <button
        type="button"
        role="switch"
        aria-checked={checked}
        disabled={disabled}
        onClick={toggle}
        className={`relative inline-flex ${dims} shrink-0 items-center rounded-full transition-colors ${
          checked ? "bg-amber-500" : "bg-slate-200"
        } ${disabled ? "cursor-not-allowed opacity-50" : "cursor-pointer"}`}
      >
        <span
          className={`inline-block ${knobDims} transform rounded-full bg-white shadow transition-transform ${
            checked ? translate : "translate-x-0.5"
          }`}
        />
      </button>
      {size === "md" && (
        <span className="text-xs font-medium text-slate-600">
          {checked ? "Needs human" : "Handled"}
        </span>
      )}
    </div>
  );
}
