"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { api, type LeadStage, type LostReason } from "@/lib/api";
import { lostReasonLabel } from "@/app/contacts/contact-format";

// The outcomes an owner records with one tap, in the order a job moves.
const OUTCOMES: { stage: LeadStage; label: string; hint: string }[] = [
  { stage: "booked", label: "Booked", hint: "A visit or job is scheduled" },
  { stage: "quoted", label: "Quoted", hint: "They got an estimate and haven't decided" },
  { stage: "completed", label: "Completed", hint: "The work was done" },
  { stage: "lost", label: "Lost", hint: "They didn't go ahead" },
];

// Stages an owner can undo back to an open request: a mis-tapped Lost, or a
// quote that's being renegotiated. Not Completed: its finished bookings would
// still show the job as done, so reopening there would look like it failed.
const REOPENABLE_STAGES: LeadStage[] = ["lost", "quoted"];

/**
 * "What happened?": one tap to record the lead's outcome. Most jobs are
 * scheduled and done outside Avansa, so this is how the Contacts page, the
 * follow-up list and the Overview learn about them. Lost asks for a reason
 * first. Lost and Quoted can be reopened as an open Lead. Nothing here
 * messages the customer.
 */
export function LeadOutcome({
  leadId,
  stage,
  lostReason,
  lostNote,
}: {
  leadId: string;
  stage: LeadStage;
  lostReason: LostReason | null;
  lostNote: string | null;
}) {
  const router = useRouter();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [choosingLostReason, setChoosingLostReason] = useState(false);
  const [reason, setReason] = useState<LostReason | "">(lostReason ?? "");
  const [note, setNote] = useState(lostNote ?? "");

  async function save(next: LeadStage) {
    setSaving(true);
    setError(null);
    try {
      if (next === "lost") {
        if (!reason) {
          setError("Pick why they didn't go ahead.");
          return;
        }
        await api.updateLead(leadId, { stage: "lost", lost_reason: reason, lost_note: note });
      } else {
        await api.updateLead(leadId, { stage: next });
      }
      setChoosingLostReason(false);
      router.refresh();
    } catch {
      setError("Couldn't save. Try again.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="space-y-3 text-sm">
      <div className="grid grid-cols-2 gap-2">
        {OUTCOMES.map((outcome) => {
          const current = stage === outcome.stage;
          return (
            <button
              key={outcome.stage}
              type="button"
              title={outcome.hint}
              disabled={saving}
              onClick={() => (outcome.stage === "lost" ? setChoosingLostReason(true) : void save(outcome.stage))}
              className={
                current
                  ? "rounded-md bg-slate-900 px-3 py-2 font-medium text-white"
                  : "rounded-md border border-slate-200 px-3 py-2 font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
              }
            >
              {outcome.label}
            </button>
          );
        })}
      </div>
      {choosingLostReason ? (
        <div className="space-y-2 rounded-md border border-slate-200 p-3">
          <label className="block">
            <span className="text-xs text-slate-500">Why didn&apos;t they go ahead?</span>
            <select
              value={reason}
              onChange={(event) => setReason(event.target.value as LostReason)}
              className="mt-1 w-full rounded-md border border-slate-200 bg-white px-2 py-1.5"
            >
              <option value="">Pick a reason</option>
              {(Object.keys(lostReasonLabel) as LostReason[]).map((value) => (
                <option key={value} value={value}>
                  {lostReasonLabel[value]}
                </option>
              ))}
            </select>
          </label>
          <label className="block">
            <span className="text-xs text-slate-500">Note (optional)</span>
            <input
              value={note}
              onChange={(event) => setNote(event.target.value)}
              placeholder="e.g. went with a cheaper quote"
              className="mt-1 w-full rounded-md border border-slate-200 px-2 py-1.5"
            />
          </label>
          <div className="flex gap-2">
            <button
              type="button"
              disabled={saving}
              onClick={() => void save("lost")}
              className="rounded-md bg-slate-900 px-3 py-1.5 font-medium text-white disabled:opacity-50"
            >
              {saving ? "Saving…" : "Mark lost"}
            </button>
            <button
              type="button"
              onClick={() => setChoosingLostReason(false)}
              className="rounded-md border border-slate-200 px-3 py-1.5 font-medium text-slate-700"
            >
              Cancel
            </button>
          </div>
        </div>
      ) : null}
      {REOPENABLE_STAGES.includes(stage) && !choosingLostReason ? (
        <button
          type="button"
          disabled={saving}
          onClick={() => void save("new")}
          className="text-xs text-slate-500 underline underline-offset-2 hover:text-slate-800 disabled:opacity-50"
        >
          Reopen as Lead
        </button>
      ) : null}
      {stage === "lost" && lostReason && !choosingLostReason ? (
        <p className="text-xs text-slate-500">
          Lost: {lostReasonLabel[lostReason]}
          {lostNote ? ` — ${lostNote}` : ""}
        </p>
      ) : null}
      {error ? <p className="text-xs text-red-700">{error}</p> : null}
    </div>
  );
}
