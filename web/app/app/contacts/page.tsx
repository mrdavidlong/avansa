import type { Route } from "next";
import Link from "next/link";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page-header";
import { type ContactList, type ContactSort, type ContactStage } from "@/lib/api";
import { serverApi } from "@/lib/server-api";
import { requireAuth } from "@/lib/require-auth";
import {
  CONTACT_STAGE_ORDER,
  contactStageClass,
  contactStageLabel,
  formatPhone,
  formatRelative,
  lostReasonLabel,
} from "./contact-format";
import { ExportContacts } from "./export-contacts";
import { StageKey } from "./stage-key";

// Contacts per page.
const PAGE_SIZE = 50;

const SORT_OPTIONS: { value: ContactSort; label: string }[] = [
  { value: "last_contact", label: "Last contact" },
  { value: "last_job", label: "Last job" },
  { value: "name", label: "Name" },
];

type Filters = {
  q: string;
  stage: ContactStage | null;
  customersOnly: boolean;
  filtered: boolean; // showing the hidden contacts (spam, vendors, ...)
  quoteWaiting: boolean; // only quotes with no answer for 2+ days
  pastAppointment: boolean; // only Booked contacts whose visit passed with no outcome
  sort: ContactSort;
  page: number; // 0-based
};

function readFilters(searchParams: Record<string, string | string[] | undefined>): Filters {
  const one = (key: string) => {
    const value = searchParams[key];
    return Array.isArray(value) ? value[0] : value;
  };
  const stage = one("stage");
  const sort = one("sort");
  const page = Number.parseInt(one("page") ?? "0", 10);
  return {
    q: one("q") ?? "",
    stage: CONTACT_STAGE_ORDER.includes(stage as ContactStage) ? (stage as ContactStage) : null,
    customersOnly: one("customers") === "1",
    filtered: one("filtered") === "1",
    quoteWaiting: one("quotes") === "waiting",
    pastAppointment: one("appointments") === "past",
    sort: SORT_OPTIONS.some((option) => option.value === sort) ? (sort as ContactSort) : "last_contact",
    page: Number.isFinite(page) && page > 0 ? page : 0,
  };
}

/** The URL for these filters with some changed, so chips and paging are plain links. */
function hrefFor(filters: Filters, changes: Partial<Filters>): Route {
  const next = { ...filters, page: 0, ...changes };
  const params = new URLSearchParams();
  if (next.q) params.set("q", next.q);
  if (next.stage) params.set("stage", next.stage);
  if (next.customersOnly) params.set("customers", "1");
  if (next.filtered) params.set("filtered", "1");
  if (next.quoteWaiting) params.set("quotes", "waiting");
  if (next.pastAppointment) params.set("appointments", "past");
  if (next.sort !== "last_contact") params.set("sort", next.sort);
  if (next.page > 0) params.set("page", String(next.page));
  const qs = params.toString();
  return `/contacts${qs ? `?${qs}` : ""}` as Route;
}

async function getContacts(filters: Filters): Promise<{ list: ContactList | null; tz: string | null }> {
  try {
    const sapi = await serverApi();
    const [list, business] = await Promise.all([
      sapi.listContacts({
        q: filters.q || undefined,
        stage: filters.stage ?? undefined,
        customersOnly: filters.customersOnly,
        filtered: filters.filtered,
        quoteWaiting: filters.quoteWaiting,
        pastAppointment: filters.pastAppointment,
        sort: filters.sort,
        limit: PAGE_SIZE,
        offset: filters.page * PAGE_SIZE,
      }),
      sapi.getBusiness().catch(() => null),
    ]);
    return { list, tz: business?.timezone ?? null };
  } catch (err) {
    console.error("[contacts/page] failed to load contacts:", err);
    return { list: null, tz: null };
  }
}

function Chip({ href, active, label, count }: { href: Route; active: boolean; label: string; count: number }) {
  return (
    <Link
      href={href}
      className={
        active
          ? "rounded-full bg-navy-950 px-3 py-1 text-xs font-medium text-white"
          : "rounded-full border border-slate-200 bg-white px-3 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
      }
    >
      {label} <span className={active ? "text-slate-300" : "text-slate-400"}>{count}</span>
    </Link>
  );
}

export default async function ContactsPage({
  searchParams,
}: {
  searchParams: Record<string, string | string[] | undefined>;
}) {
  requireAuth();
  const filters = readFilters(searchParams);
  const { list, tz } = await getContacts(filters);

  return (
    <div>
      <PageHeader
        title="Contacts"
        description="Everyone your front office has talked to, and how far their latest request got."
        action={
          <div className="flex items-start gap-2">
            {list !== null ? (
              <ExportContacts
                filters={{
                  q: filters.q || undefined,
                  stage: filters.stage ?? undefined,
                  customersOnly: filters.customersOnly,
                  filtered: filters.filtered,
                  quoteWaiting: filters.quoteWaiting,
                  pastAppointment: filters.pastAppointment,
                  sort: filters.sort,
                }}
                count={list.total}
              />
            ) : null}
            <Link
              href="/contacts/campaigns"
              className="rounded-md border border-slate-200 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50"
            >
              Email campaigns
            </Link>
            <Link
              href="/contacts/import"
              className="rounded-md border border-slate-200 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50"
            >
              Import contacts
            </Link>
          </div>
        }
      />

      {list === null ? (
        <Card>
          <CardContent className="p-6 text-sm text-red-700">
            Contacts couldn&apos;t be loaded. Refresh the page to try again.
          </CardContent>
        </Card>
      ) : (
        <Card>
          <CardHeader className="gap-3">
            <form action="/contacts" className="flex flex-wrap items-center gap-2">
              {filters.stage ? <input type="hidden" name="stage" value={filters.stage} /> : null}
              {filters.customersOnly ? <input type="hidden" name="customers" value="1" /> : null}
              {filters.filtered ? <input type="hidden" name="filtered" value="1" /> : null}
              {filters.quoteWaiting ? <input type="hidden" name="quotes" value="waiting" /> : null}
              {filters.pastAppointment ? <input type="hidden" name="appointments" value="past" /> : null}
              <input
                type="search"
                name="q"
                defaultValue={filters.q}
                placeholder="Search name, phone or email"
                className="w-full max-w-xs rounded-md border border-slate-200 px-3 py-1.5 text-sm"
              />
              <select
                name="sort"
                defaultValue={filters.sort}
                className="rounded-md border border-slate-200 px-2 py-1.5 text-sm"
                aria-label="Sort by"
              >
                {SORT_OPTIONS.map((option) => (
                  <option key={option.value} value={option.value}>
                    Sort: {option.label}
                  </option>
                ))}
              </select>
              <button
                type="submit"
                className="rounded-md bg-navy-950 px-3 py-1.5 text-sm font-medium text-white"
              >
                Search
              </button>
            </form>
            <div className="flex flex-wrap gap-2">
              <Chip
                href={hrefFor(filters, { stage: null, customersOnly: false, filtered: false, quoteWaiting: false, pastAppointment: false })}
                active={!filters.stage && !filters.customersOnly && !filters.filtered && !filters.quoteWaiting && !filters.pastAppointment}
                label="All"
                count={list.all_count}
              />
              {CONTACT_STAGE_ORDER.map((stage) => (
                <Chip
                  key={stage}
                  href={hrefFor(filters, { stage, customersOnly: false, filtered: false, quoteWaiting: false, pastAppointment: false })}
                  active={filters.stage === stage && !filters.filtered && !filters.quoteWaiting && !filters.pastAppointment}
                  label={contactStageLabel[stage]}
                  count={list.stage_counts[stage] ?? 0}
                />
              ))}
              <Chip
                href={hrefFor(filters, { stage: null, customersOnly: true, filtered: false, quoteWaiting: false, pastAppointment: false })}
                active={filters.customersOnly && !filters.filtered}
                label="Customers"
                count={list.customer_count}
              />
              <Chip
                href={hrefFor(filters, { stage: null, customersOnly: false, filtered: true, quoteWaiting: false, pastAppointment: false })}
                active={filters.filtered}
                label="Filtered"
                count={list.filtered_count}
              />
              {list.quote_waiting_count > 0 || filters.quoteWaiting ? (
                <Chip
                  href={hrefFor(filters, { stage: null, customersOnly: false, filtered: false, quoteWaiting: true, pastAppointment: false })}
                  active={filters.quoteWaiting}
                  label="Quotes waiting 2+ days"
                  count={list.quote_waiting_count}
                />
              ) : null}
              {list.past_appointment_count > 0 || filters.pastAppointment ? (
                <Chip
                  href={hrefFor(filters, {
                    stage: null,
                    customersOnly: false,
                    filtered: false,
                    quoteWaiting: false,
                    pastAppointment: true,
                  })}
                  active={filters.pastAppointment}
                  label="Past appointments: what happened?"
                  count={list.past_appointment_count}
                />
              ) : null}
            </div>
            <StageKey showLastJob />
          </CardHeader>
          <CardContent className="p-0">
            {filters.filtered ? (
              <p className="px-5 pb-3 text-sm text-slate-500">
                Spam, sales calls, wrong numbers and job seekers, hidden from your contacts. Open one and
                choose &quot;This is a real contact&quot; if the AI got it wrong.
              </p>
            ) : null}
            {filters.pastAppointment ? (
              <p className="px-5 pb-3 text-sm text-slate-500">
                Their appointment time has passed and nobody has recorded how it went. Open each request
                and tap What happened? (Completed, Quoted or Lost) to clear it from this list.
              </p>
            ) : null}
            {list.contacts.length === 0 ? (
              <p className="px-5 pb-6 text-sm text-slate-500">
                {filters.filtered
                  ? "Nothing filtered out."
                  : filters.q || filters.stage || filters.customersOnly || filters.quoteWaiting || filters.pastAppointment
                  ? "No contacts match these filters."
                  : "No contacts yet. Everyone who calls, texts or chats with your AI receptionist shows up here, or import your existing customer list."}
              </p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-sm">
                  <thead className="border-y border-slate-200 bg-slate-50 text-xs uppercase tracking-wide text-slate-500">
                    <tr>
                      <th className="px-5 py-2 font-medium">Name</th>
                      <th className="px-5 py-2 font-medium">Stage</th>
                      <th className="px-5 py-2 font-medium">Latest request</th>
                      <th className="px-5 py-2 font-medium">Phone</th>
                      <th className="px-5 py-2 font-medium">Last contact</th>
                      <th className="px-5 py-2 font-medium">Last job</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {list.contacts.map((contact) => (
                      <tr key={contact.id} className="hover:bg-slate-50">
                        <td className="px-5 py-3">
                          <Link href={`/contacts/${contact.id}`} className="font-medium text-slate-900 underline underline-offset-2">
                            {/* No saved name shows a dash like every other empty column; the
                                number already has its own Phone column, so repeating it here
                                read like a bug. The dash stays a link to the contact. */}
                            {contact.name || "—"}
                          </Link>
                          {contact.email ? <div className="text-xs text-slate-500">{contact.email}</div> : null}
                        </td>
                        <td className="px-5 py-3">
                          <div className="flex flex-wrap gap-1">
                            {contact.stage ? (
                              <span className={`rounded-full px-2 py-0.5 text-xs font-medium ${contactStageClass[contact.stage]}`}>
                                {contactStageLabel[contact.stage]}
                              </span>
                            ) : (
                              <span className="text-slate-400">—</span>
                            )}
                            {contact.is_customer ? (
                              <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-xs font-medium text-emerald-700">
                                Customer
                              </span>
                            ) : null}
                          </div>
                          {contact.stage === "lost" && contact.lost_reason ? (
                            <div className="mt-1 text-xs text-slate-500">{lostReasonLabel[contact.lost_reason]}</div>
                          ) : null}
                          {contact.stage === "quoted" && contact.stage_changed_at ? (
                            <div className="mt-1 text-xs text-slate-500">
                              since {formatRelative(contact.stage_changed_at, tz)}
                            </div>
                          ) : null}
                        </td>
                        <td className="px-5 py-3 text-slate-700">{contact.latest_service ?? "—"}</td>
                        <td className="whitespace-nowrap px-5 py-3 text-slate-700">{formatPhone(contact.phone) || "—"}</td>
                        <td className="whitespace-nowrap px-5 py-3 text-slate-700">
                          {formatRelative(contact.last_contact_at, tz)}
                        </td>
                        <td className="whitespace-nowrap px-5 py-3 text-slate-700">
                          {formatRelative(contact.last_job_at, tz)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {list.total > PAGE_SIZE ? (
              <div className="flex items-center justify-between border-t border-slate-200 px-5 py-3 text-sm text-slate-600">
                <span>
                  {filters.page * PAGE_SIZE + 1}–{Math.min((filters.page + 1) * PAGE_SIZE, list.total)} of {list.total}
                </span>
                <div className="flex gap-3">
                  {filters.page > 0 ? (
                    <Link href={hrefFor(filters, { page: filters.page - 1 })} className="underline underline-offset-2">
                      Previous
                    </Link>
                  ) : null}
                  {(filters.page + 1) * PAGE_SIZE < list.total ? (
                    <Link href={hrefFor(filters, { page: filters.page + 1 })} className="underline underline-offset-2">
                      Next
                    </Link>
                  ) : null}
                </div>
              </div>
            ) : null}
          </CardContent>
        </Card>
      )}
    </div>
  );
}
