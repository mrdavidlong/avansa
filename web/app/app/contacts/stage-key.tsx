import { CONTACT_STAGE_ORDER, contactStageDescription, contactStageLabel } from "./contact-format";

/**
 * A plain-English key for the stage pills, shown above the Contacts and Leads
 * lists so owners don't have to guess what "Lead" or "Quoted" means or who set
 * it. `showLastJob` adds a line for the Contacts list's Last job column, which
 * stays empty until a job is marked Completed and confused owners.
 */
export function StageKey({ showLastJob = false }: { showLastJob?: boolean }) {
  return (
    <dl className="grid gap-x-6 gap-y-1 text-xs text-slate-500 sm:grid-cols-2 lg:grid-cols-3">
      {CONTACT_STAGE_ORDER.map((stage) => (
        <div key={stage}>
          <dt className="inline font-medium text-slate-700">{contactStageLabel[stage]}:</dt>{" "}
          <dd className="inline">{contactStageDescription[stage]}</dd>
        </div>
      ))}
      {showLastJob ? (
        <div>
          <dt className="inline font-medium text-slate-700">Last job:</dt>{" "}
          <dd className="inline">Date of their last completed job. Empty until a job is Completed.</dd>
        </div>
      ) : null}
    </dl>
  );
}
