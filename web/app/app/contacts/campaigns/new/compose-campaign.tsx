"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import {
  api,
  type CampaignFilters,
  type CampaignPreview,
  type CampaignSettings,
  type ContactStage,
  type LostReason,
} from "@/lib/api";
import { CONTACT_STAGE_ORDER, contactStageLabel, lostReasonLabel } from "../../contact-format";

// "Haven't had a job in…" choices, in days.
const NO_JOB_OPTIONS: { days: number; label: string }[] = [
  { days: 90, label: "3 months" },
  { days: 180, label: "6 months" },
  { days: 365, label: "a year" },
];

/** The API's error detail, or a fallback sentence. */
function errorMessage(err: unknown, fallback: string): string {
  const text = err instanceof Error ? err.message : String(err);
  if (text.startsWith("API 403")) return "Only the business owner can send campaigns.";
  const match = text.match(/"detail":"([^"]+)"/);
  return match ? match[1] : fallback;
}

/**
 * Compose and send one campaign: who (filters, with a live count of who it
 * reaches and who's left out), what (subject and message, optionally drafted
 * by the AI), a preview of the exact email with its footer, then a two-step
 * send. The mailing address is asked for here the first time, since it goes
 * in every footer.
 */
export function ComposeCampaign() {
  const router = useRouter();
  const [settings, setSettings] = useState<CampaignSettings | null>(null);
  const [address, setAddress] = useState("");
  const [filters, setFilters] = useState<CampaignFilters>({ customers_only: true });
  const [preview, setPreview] = useState<CampaignPreview | null>(null);
  const [goal, setGoal] = useState("");
  const [subject, setSubject] = useState("");
  const [body, setBody] = useState("");
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .getCampaignSettings()
      .then((current) => {
        setSettings(current);
        setAddress(current.mailing_address ?? "");
      })
      .catch((err) => setError(errorMessage(err, "Couldn't load your settings.")));
  }, []);

  useEffect(() => {
    const timer = setTimeout(() => {
      api
        .previewCampaign(filters)
        .then(setPreview)
        .catch(() => setPreview(null));
    }, 250);
    return () => clearTimeout(timer);
  }, [filters]);

  async function saveAddress() {
    setError(null);
    try {
      setSettings(await api.saveMailingAddress(address));
    } catch (err) {
      setError(errorMessage(err, "Couldn't save the address."));
    }
  }

  async function draft() {
    setBusy(true);
    setError(null);
    try {
      const copy = await api.draftCampaign(goal);
      setSubject(copy.subject);
      setBody(copy.body);
    } catch (err) {
      setError(errorMessage(err, "The AI couldn't draft it. Try again or write it yourself."));
    } finally {
      setBusy(false);
    }
  }

  async function send() {
    setBusy(true);
    setError(null);
    try {
      await api.startCampaign({ subject, body, filters });
      router.push("/contacts/campaigns");
    } catch (err) {
      setError(errorMessage(err, "Couldn't start the campaign."));
      setConfirming(false);
    } finally {
      setBusy(false);
    }
  }

  const ready = Boolean(settings?.email_ready && settings.mailing_address && !settings.paused_reason);
  const canSend = ready && subject.trim() && body.trim() && (preview?.will_send ?? 0) > 0;

  return (
    <div className="space-y-6 text-sm">
      {settings && !settings.email_ready ? (
        <p className="rounded-md border border-amber-200 bg-amber-50 p-3 text-amber-900">
          Email isn&apos;t set up for your account yet, so this can&apos;t be sent. You can still draft it.
        </p>
      ) : null}
      {settings?.paused_reason ? (
        <p className="rounded-md border border-amber-200 bg-amber-50 p-3 text-amber-900">
          Campaigns are paused: {settings.paused_reason}
        </p>
      ) : null}

      <Card>
        <CardHeader>
          <h2 className="font-semibold text-slate-900">1. Your mailing address</h2>
        </CardHeader>
        <CardContent className="space-y-2">
          <p className="text-slate-500">
            The law requires it in every marketing email. A PO box or a mailbox service (like a UPS Store box)
            is fine, so you don&apos;t have to share a home address.
          </p>
          <div className="flex flex-wrap gap-2">
            <input
              value={address}
              onChange={(event) => setAddress(event.target.value)}
              placeholder="PO Box 123, Bellevue, WA 98004"
              className="w-full max-w-md rounded-md border border-slate-200 px-3 py-1.5"
            />
            <button
              type="button"
              disabled={address.trim().length < 5 || address.trim() === (settings?.mailing_address ?? "")}
              onClick={() => void saveAddress()}
              className="rounded-md border border-slate-200 px-3 py-1.5 font-medium text-slate-700 disabled:opacity-50"
            >
              Save
            </button>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <h2 className="font-semibold text-slate-900">2. Who gets it</h2>
        </CardHeader>
        <CardContent className="space-y-3">
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={Boolean(filters.customers_only)}
                onChange={(event) => setFilters({ ...filters, customers_only: event.target.checked })}
              />
              Customers only (they&apos;ve had work done)
            </label>
            <label className="block">
              <span className="text-xs text-slate-500">Stage</span>
              <select
                value={filters.stage ?? ""}
                onChange={(event) =>
                  setFilters({
                    ...filters,
                    stage: (event.target.value || undefined) as ContactStage | undefined,
                    lost_reason: event.target.value === "lost" ? filters.lost_reason : undefined,
                  })
                }
                className="mt-1 w-full rounded-md border border-slate-200 bg-white px-2 py-1.5"
              >
                <option value="">Any stage</option>
                {CONTACT_STAGE_ORDER.map((stage) => (
                  <option key={stage} value={stage}>
                    {contactStageLabel[stage]}
                  </option>
                ))}
              </select>
            </label>
            {filters.stage === "lost" ? (
              <label className="block">
                <span className="text-xs text-slate-500">Lost because</span>
                <select
                  value={filters.lost_reason ?? ""}
                  onChange={(event) =>
                    setFilters({ ...filters, lost_reason: (event.target.value || undefined) as LostReason | undefined })
                  }
                  className="mt-1 w-full rounded-md border border-slate-200 bg-white px-2 py-1.5"
                >
                  <option value="">Any reason</option>
                  {(Object.keys(lostReasonLabel) as LostReason[]).map((reason) => (
                    <option key={reason} value={reason}>
                      {lostReasonLabel[reason]}
                    </option>
                  ))}
                </select>
              </label>
            ) : null}
            <label className="block">
              <span className="text-xs text-slate-500">No job in at least</span>
              <select
                value={filters.no_job_in_days ?? ""}
                onChange={(event) =>
                  setFilters({ ...filters, no_job_in_days: event.target.value ? Number(event.target.value) : undefined })
                }
                className="mt-1 w-full rounded-md border border-slate-200 bg-white px-2 py-1.5"
              >
                <option value="">Any time</option>
                {NO_JOB_OPTIONS.map((option) => (
                  <option key={option.days} value={option.days}>
                    {option.label}
                  </option>
                ))}
              </select>
            </label>
          </div>
          {preview ? (
            <p className="text-slate-700">
              <strong>{preview.will_send}</strong> {preview.will_send === 1 ? "person" : "people"} will get it.
              {preview.no_email + preview.unsubscribed + preview.recently_emailed > 0
                ? ` Left out: ${preview.no_email} with no email, ${preview.unsubscribed} unsubscribed, ${preview.recently_emailed} emailed in the last week.`
                : ""}
            </p>
          ) : null}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <h2 className="font-semibold text-slate-900">3. The email</h2>
        </CardHeader>
        <CardContent className="space-y-3">
          <div className="flex flex-wrap gap-2">
            <input
              value={goal}
              onChange={(event) => setGoal(event.target.value)}
              placeholder="What's it for? e.g. remind people it's furnace tune-up season"
              className="w-full max-w-md rounded-md border border-slate-200 px-3 py-1.5"
            />
            <button
              type="button"
              disabled={busy || goal.trim().length < 3}
              onClick={() => void draft()}
              className="rounded-md border border-slate-200 px-3 py-1.5 font-medium text-slate-700 disabled:opacity-50"
            >
              {busy ? "Drafting…" : "Draft with AI"}
            </button>
          </div>
          <label className="block">
            <span className="text-xs text-slate-500">Subject</span>
            <input
              value={subject}
              onChange={(event) => setSubject(event.target.value)}
              maxLength={200}
              className="mt-1 w-full rounded-md border border-slate-200 px-3 py-1.5"
            />
          </label>
          <label className="block">
            <span className="text-xs text-slate-500">
              Message (we add &quot;Hi &lt;first name&gt;,&quot;, your business name and the required footer)
            </span>
            <textarea
              value={body}
              onChange={(event) => setBody(event.target.value)}
              rows={8}
              className="mt-1 w-full rounded-md border border-slate-200 p-3"
            />
          </label>
          {body.trim() ? (
            <div className="rounded-md bg-slate-50 p-3 text-xs whitespace-pre-wrap text-slate-700">
              {`Hi Ana,\n\n${body.trim()}\n\n<your business name>\n\n—\nThis is a promotional email from <your business name>. You're getting it because you've worked with or contacted us.\n<your business name> · ${settings?.mailing_address ?? "<your mailing address>"}\nUnsubscribe (one click, no login): <link>`}
            </div>
          ) : null}
        </CardContent>
      </Card>

      {error ? <p className="text-red-700">{error}</p> : null}

      {confirming ? (
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-slate-700">
            Send &quot;{subject}&quot; to {preview?.will_send ?? 0} people? This can&apos;t be unsent.
          </span>
          <button
            type="button"
            disabled={busy}
            onClick={() => void send()}
            className="rounded-md bg-navy-950 px-4 py-2 font-medium text-white disabled:opacity-50"
          >
            {busy ? "Starting…" : "Yes, send"}
          </button>
          <button
            type="button"
            onClick={() => setConfirming(false)}
            className="rounded-md border border-slate-200 px-4 py-2 font-medium text-slate-700"
          >
            Not yet
          </button>
        </div>
      ) : (
        <button
          type="button"
          disabled={!canSend}
          onClick={() => setConfirming(true)}
          className="rounded-md bg-navy-950 px-4 py-2 font-medium text-white disabled:opacity-50"
        >
          Send to {preview?.will_send ?? 0} {preview?.will_send === 1 ? "person" : "people"}
        </button>
      )}
    </div>
  );
}
