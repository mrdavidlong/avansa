// Shared labels and formatting for the Contacts pages.
import { type ContactStage, type LostReason } from "@/lib/api";

// The stage filter chips, in the order the owner reads a request's progress.
export const CONTACT_STAGE_ORDER: ContactStage[] = ["contacted", "lead", "booked", "quoted", "completed", "lost"];

export const contactStageLabel: Record<ContactStage, string> = {
  contacted: "Contacted",
  lead: "Lead",
  booked: "Booked",
  quoted: "Quoted",
  completed: "Completed",
  lost: "Lost",
};

export const contactStageClass: Record<ContactStage, string> = {
  contacted: "bg-slate-100 text-slate-700",
  lead: "bg-amber-50 text-amber-700",
  booked: "bg-blue-50 text-blue-700",
  quoted: "bg-violet-50 text-violet-700",
  completed: "bg-emerald-50 text-emerald-700",
  lost: "bg-rose-50 text-rose-700",
};

// What each stage means, shown above the list so an owner can read the pills
// without guessing. Must match how app/services/contacts.py derives the stage.
export const contactStageDescription: Record<ContactStage, string> = {
  contacted: "Talked with your front office but never asked for service.",
  lead: "Asked for service; nothing scheduled yet (or the booking was cancelled).",
  booked: "Has an appointment scheduled.",
  quoted: "You marked that you sent them a quote.",
  completed: "The job is done: you marked it Completed, or its booking was completed.",
  lost: "You marked that the job isn't happening.",
};

// Why a lead was lost, as the owner picks and reads it.
export const lostReasonLabel: Record<LostReason, string> = {
  price: "Price",
  competitor: "Went with someone else",
  estimate_only: "Just wanted an estimate",
  decided_not_to: "Decided not to do it",
  no_response: "Never responded",
  out_of_scope: "Outside our area or services",
  other: "Other",
};

// What kind of caller a conversation was, as the contact page shows it.
export const callerTypeLabel: Record<string, string> = {
  prospect: "Prospect",
  existing_customer: "Past customer",
  spam: "Spam",
  vendor: "Vendor / sales",
  wrong_number: "Wrong number",
  job_seeker: "Job seeker",
  unsure: "Unclear",
};

// Contact-page field names, as the edit history shows them.
export const contactFieldLabel: Record<string, string> = {
  name: "Name",
  phone: "Phone",
  email: "Email",
  address: "Address",
};

/** "+14255550101" -> "(425) 555-0101"; anything else (international) unchanged. */
export function formatPhone(phone: string | null): string {
  if (!phone) return "";
  const match = phone.match(/^\+1(\d{3})(\d{3})(\d{4})$/);
  return match ? `(${match[1]}) ${match[2]}-${match[3]}` : phone;
}

/**
 * A short relative time for "last contact" ("2h ago", "3d ago", "Oct 4").
 * Dates older than a month show the date in the business's timezone, since
 * the server renders in UTC on Vercel.
 */
export function formatRelative(iso: string | null, tz: string | null, now: Date = new Date()): string {
  if (!iso) return "—";
  const then = new Date(iso);
  const minutes = Math.round((now.getTime() - then.getTime()) / 60000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.round(hours / 24);
  if (days < 30) return `${days}d ago`;
  return then.toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    year: then.getFullYear() === now.getFullYear() ? undefined : "numeric",
    timeZone: tz ?? "UTC",
  });
}

/** A date and time in the business's timezone, e.g. "Nov 16, 2026, 2:30 PM". */
export function formatDateTime(iso: string, tz: string | null): string {
  return new Date(iso).toLocaleString("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit",
    timeZone: tz ?? "UTC",
  });
}
