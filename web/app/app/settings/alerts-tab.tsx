"use client";

// Settings → Team & alerts: who gets alerts (and how), which events alert
// them, and what the AI treats as an emergency. Replaces the old single
// "Your cell phone" Notifications tab (docs/plans/escalation.md, Phase 2).

import { useEffect, useState } from "react";
import { ArrowDown, ArrowUp, Plus, Trash2 } from "lucide-react";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import {
  api,
  type AlertRecipient,
  type AlertRecipientInput,
  type Business,
  type EmergencyRule,
  type EmergencyRules,
  type LiveTransferMode,
  type LiveTransferSetting,
} from "@/lib/api";

// Mirrors app.models.NOTIFY_EVENTS on the backend — keep the two in sync.
const NOTIFY_EVENT_OPTIONS: { key: string; label: string; desc: string; default: boolean }[] = [
  {
    key: "escalation",
    label: "A customer needs a person",
    desc: "A callback request, a complaint, or an emergency — the same trigger as the \"Needs Human\" badge.",
    default: true,
  },
  {
    key: "booking",
    label: "A new booking is made",
    desc: "The AI booked an appointment on your calendar.",
    default: true,
  },
  {
    key: "lead",
    label: "A new lead comes in",
    desc: "A customer's info was captured, whether or not it turned into a booking.",
    default: true,
  },
  {
    key: "every_conversation",
    label: "Every conversation",
    desc: "Every single chat or call, even routine ones. Off by default — most owners find this too noisy.",
    default: false,
  },
];

const EMPTY_PERSON: AlertRecipientInput = {
  name: "",
  phone: "",
  email: "",
  sms_enabled: true,
  email_enabled: false,
  takes_live_calls: false,
};

const INPUT_CLASS =
  "rounded-md border border-slate-200 px-3 py-2 text-sm disabled:bg-slate-50 disabled:text-slate-400";

/** The API's 422 detail ("API 422: {"detail": "..."}") as a plain sentence for the form. */
function apiErrorMessage(error: unknown): string {
  const raw = error instanceof Error ? error.message : String(error);
  const json = raw.replace(/^API \d+:\s*/, "");
  try {
    const detail = JSON.parse(json).detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail) && detail[0]?.msg) return String(detail[0].msg);
  } catch {
    // Not JSON: show the raw message.
  }
  return raw;
}

function ConsentBadge({ person }: { person: AlertRecipient }) {
  if (!person.sms_enabled || !person.phone) return null;
  if (person.sms_consent === "granted") {
    return <span className="text-xs text-emerald-700">Texts on (replied YES)</span>;
  }
  if (person.sms_consent === "declined") {
    return <span className="text-xs text-red-700">Opted out (replied STOP)</span>;
  }
  return (
    <span className="text-xs text-amber-700">
      Waiting for them to reply YES{person.consent_requested_at ? "" : " (request not sent)"}
    </span>
  );
}

function PersonForm({
  value,
  onChange,
  disabled,
}: {
  value: AlertRecipientInput;
  onChange: (next: AlertRecipientInput) => void;
  disabled: boolean;
}) {
  const set = (patch: Partial<AlertRecipientInput>) => onChange({ ...value, ...patch });
  return (
    <div className="grid gap-2 sm:grid-cols-3">
      <input
        value={value.name}
        onChange={(e) => set({ name: e.target.value })}
        disabled={disabled}
        placeholder="Name (e.g. Sara, dispatch)"
        className={INPUT_CLASS}
      />
      <input
        value={value.phone ?? ""}
        onChange={(e) => set({ phone: e.target.value })}
        disabled={disabled}
        placeholder="Cell phone"
        className={INPUT_CLASS}
      />
      <input
        value={value.email ?? ""}
        onChange={(e) => set({ email: e.target.value })}
        disabled={disabled}
        placeholder="Email (optional)"
        className={INPUT_CLASS}
      />
      <div className="flex flex-wrap gap-4 text-xs text-slate-600 sm:col-span-3">
        <label className="flex items-center gap-1.5">
          <input
            type="checkbox"
            checked={value.sms_enabled}
            onChange={(e) => set({ sms_enabled: e.target.checked })}
            disabled={disabled}
          />
          Text alerts
        </label>
        <label className="flex items-center gap-1.5">
          <input
            type="checkbox"
            checked={value.email_enabled}
            onChange={(e) => set({ email_enabled: e.target.checked })}
            disabled={disabled}
          />
          Email alerts
        </label>
        <label className="flex items-center gap-1.5" title="During a phone emergency the AI can ring these people, in list order (see below).">
          <input
            type="checkbox"
            checked={value.takes_live_calls}
            onChange={(e) => set({ takes_live_calls: e.target.checked })}
            disabled={disabled}
          />
          Takes live emergency calls (personal cell only)
        </label>
      </div>
    </div>
  );
}

function AlertListSection({ live }: { live: boolean }) {
  const [people, setPeople] = useState<AlertRecipient[]>([]);
  const [loading, setLoading] = useState(true);
  const [editing, setEditing] = useState<Record<string, AlertRecipientInput>>({});
  const [draft, setDraft] = useState<AlertRecipientInput | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .listAlertRecipients()
      .then(setPeople)
      .catch((e) => setError(apiErrorMessage(e)))
      .finally(() => setLoading(false));
  }, []);

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (e) {
      setError(apiErrorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  const replace = (updated: AlertRecipient) =>
    setPeople((prev) => prev.map((p) => (p.id === updated.id ? updated : p)));

  function move(index: number, offset: number) {
    const ids = people.map((p) => p.id);
    const target = index + offset;
    if (target < 0 || target >= ids.length) return;
    [ids[index], ids[target]] = [ids[target], ids[index]];
    run(async () => setPeople(await api.reorderAlertRecipients(ids)));
  }

  return (
    <section className="flex flex-col gap-3">
      <div>
        <h3 className="text-sm font-semibold text-slate-800">Who gets alerts</h3>
        <p className="text-xs text-slate-500">
          Alerts go to everyone on this list at once. Each new number gets one text asking them to
          reply YES before any alerts are texted to them, with a contact card to save so our calls
          get through at night.
        </p>
      </div>
      {loading && <p className="text-sm text-slate-400">Loading…</p>}
      {!loading && people.length === 0 && (
        <p className="text-sm text-amber-700">
          Nobody is on the list yet, so urgent alerts only reach your login email.
        </p>
      )}
      <ul className="flex flex-col gap-3">
        {people.map((person, index) => {
          const form = editing[person.id];
          return (
            <li key={person.id} className="rounded-md border border-slate-200 p-3">
              {form ? (
                <div className="flex flex-col gap-2">
                  <PersonForm
                    value={form}
                    onChange={(next) => setEditing((prev) => ({ ...prev, [person.id]: next }))}
                    disabled={busy}
                  />
                  <div className="flex gap-2">
                    <button
                      className="rounded-md bg-slate-900 px-3 py-1.5 text-xs font-medium text-white disabled:opacity-50"
                      disabled={busy}
                      onClick={() =>
                        run(async () => {
                          replace(await api.updateAlertRecipient(person.id, form));
                          setEditing(({ [person.id]: _done, ...rest }) => rest);
                        })
                      }
                    >
                      Save
                    </button>
                    <button
                      className="rounded-md px-3 py-1.5 text-xs text-slate-600 hover:bg-slate-100"
                      onClick={() => setEditing(({ [person.id]: _cancel, ...rest }) => rest)}
                    >
                      Cancel
                    </button>
                  </div>
                </div>
              ) : (
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0 text-sm">
                    <div className="font-medium text-slate-800">
                      {index + 1}. {person.name}
                    </div>
                    <div className="text-xs text-slate-500">
                      {[person.phone, person.email].filter(Boolean).join(" · ")}
                    </div>
                    <div className="text-xs text-slate-500">
                      {[
                        person.sms_enabled && "Text",
                        person.email_enabled && "Email",
                        person.takes_live_calls && "Live emergency calls",
                      ]
                        .filter(Boolean)
                        .join(" · ")}
                    </div>
                    <ConsentBadge person={person} />
                  </div>
                  {live && (
                    <div className="flex shrink-0 items-center gap-1">
                      {person.sms_enabled && person.phone && person.sms_consent !== "granted" && (
                        <button
                          className="rounded px-2 py-1 text-xs text-slate-600 hover:bg-slate-100"
                          disabled={busy}
                          onClick={() => run(async () => replace(await api.resendAlertConsent(person.id)))}
                        >
                          Re-send YES request
                        </button>
                      )}
                      <button
                        aria-label="Move up"
                        className="rounded p-1 text-slate-500 hover:bg-slate-100 disabled:opacity-30"
                        disabled={busy || index === 0}
                        onClick={() => move(index, -1)}
                      >
                        <ArrowUp className="h-4 w-4" />
                      </button>
                      <button
                        aria-label="Move down"
                        className="rounded p-1 text-slate-500 hover:bg-slate-100 disabled:opacity-30"
                        disabled={busy || index === people.length - 1}
                        onClick={() => move(index, 1)}
                      >
                        <ArrowDown className="h-4 w-4" />
                      </button>
                      <button
                        className="rounded px-2 py-1 text-xs text-slate-600 hover:bg-slate-100"
                        onClick={() =>
                          setEditing((prev) => ({
                            ...prev,
                            [person.id]: {
                              name: person.name,
                              phone: person.phone ?? "",
                              email: person.email ?? "",
                              sms_enabled: person.sms_enabled,
                              email_enabled: person.email_enabled,
                              takes_live_calls: person.takes_live_calls,
                            },
                          }))
                        }
                      >
                        Edit
                      </button>
                      <button
                        aria-label={`Remove ${person.name}`}
                        className="rounded p-1 text-slate-500 hover:bg-red-50 hover:text-red-700"
                        disabled={busy}
                        onClick={() =>
                          run(async () => {
                            await api.removeAlertRecipient(person.id);
                            setPeople((prev) => prev.filter((p) => p.id !== person.id));
                          })
                        }
                      >
                        <Trash2 className="h-4 w-4" />
                      </button>
                    </div>
                  )}
                </div>
              )}
            </li>
          );
        })}
      </ul>
      {live && draft && (
        <div className="flex flex-col gap-2 rounded-md border border-dashed border-slate-300 p-3">
          <PersonForm value={draft} onChange={setDraft} disabled={busy} />
          <div className="flex gap-2">
            <button
              className="rounded-md bg-slate-900 px-3 py-1.5 text-xs font-medium text-white disabled:opacity-50"
              disabled={busy}
              onClick={() =>
                run(async () => {
                  const added = await api.addAlertRecipient(draft);
                  setPeople((prev) => [...prev, added]);
                  setDraft(null);
                })
              }
            >
              Add and send YES request
            </button>
            <button
              className="rounded-md px-3 py-1.5 text-xs text-slate-600 hover:bg-slate-100"
              onClick={() => setDraft(null)}
            >
              Cancel
            </button>
          </div>
        </div>
      )}
      {live && !draft && (
        <button
          className="flex w-fit items-center gap-1.5 rounded-md border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
          onClick={() => setDraft({ ...EMPTY_PERSON })}
        >
          <Plus className="h-3.5 w-3.5" /> Add a person
        </button>
      )}
      {error && <p className="text-xs text-red-700">{error}</p>}
    </section>
  );
}

function EventsSection({
  initialBusiness,
  live,
  onBusinessChange,
}: {
  initialBusiness: Business | null;
  live: boolean;
  onBusinessChange: (business: Business) => void;
}) {
  const sj = initialBusiness?.settings_json ?? {};
  const [toggles, setToggles] = useState<Record<string, boolean>>(() => {
    const initial: Record<string, boolean> = {};
    for (const opt of NOTIFY_EVENT_OPTIONS) {
      const raw = sj[`notify_on_${opt.key}`];
      initial[opt.key] = typeof raw === "boolean" ? raw : opt.default;
    }
    return initial;
  });
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);

  async function save() {
    setSaving(true);
    try {
      // PATCH /business replaces settings_json whole, so send the merged dict.
      const patch: Record<string, unknown> = { ...sj };
      for (const opt of NOTIFY_EVENT_OPTIONS) patch[`notify_on_${opt.key}`] = toggles[opt.key];
      onBusinessChange(await api.updateBusiness({ settings_json: patch }));
      setSaved(true);
      setTimeout(() => setSaved(false), 3000);
    } finally {
      setSaving(false);
    }
  }

  return (
    <section className="flex flex-col gap-3 text-sm">
      <h3 className="text-sm font-semibold text-slate-800">Alert the list when…</h3>
      {NOTIFY_EVENT_OPTIONS.map((opt) => (
        <label key={opt.key} className="flex items-start gap-3">
          <input
            type="checkbox"
            checked={toggles[opt.key] ?? opt.default}
            onChange={(e) => live && setToggles((prev) => ({ ...prev, [opt.key]: e.target.checked }))}
            disabled={!live}
            className="mt-0.5 rounded border-slate-300"
          />
          <span>
            <span className="block font-medium text-slate-800">{opt.label}</span>
            <span className="block text-xs text-slate-400">{opt.desc}</span>
          </span>
        </label>
      ))}
      {live && (
        <div className="flex items-center gap-3">
          <button
            onClick={save}
            disabled={saving}
            className="rounded-md bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-700 disabled:opacity-50"
          >
            {saving ? "Saving…" : "Save alert settings"}
          </button>
          {saved && <span className="text-xs text-emerald-600">Saved</span>}
        </div>
      )}
    </section>
  );
}

function EmergencyRulesSection({ live }: { live: boolean }) {
  const [data, setData] = useState<EmergencyRules | null>(null);
  const [rules, setRules] = useState<EmergencyRule[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  function load(next: EmergencyRules) {
    setData(next);
    setRules(next.rules.map((r) => ({ ...r })));
  }

  useEffect(() => {
    api.getEmergencyRules().then(load).catch((e) => setError(apiErrorMessage(e)));
  }, []);

  async function save(next: EmergencyRule[] | null) {
    setBusy(true);
    setError(null);
    try {
      load(await api.setEmergencyRules(next));
      setSaved(true);
      setTimeout(() => setSaved(false), 3000);
    } catch (e) {
      setError(apiErrorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  const update = (index: number, patch: Partial<EmergencyRule>) =>
    setRules((prev) => prev.map((r, i) => (i === index ? { ...r, ...patch } : r)));

  return (
    <section className="flex flex-col gap-3 text-sm">
      <div>
        <h3 className="text-sm font-semibold text-slate-800">What counts as an emergency</h3>
        <p className="text-xs text-slate-500">
          The AI listens for these in the customer&apos;s own words, confirms with one question, reads
          the safety instruction exactly as written, then sends an urgent alert. It never makes up
          safety advice of its own.
          {data?.is_default && " These are the defaults for your industry; edit them to make them yours."}
        </p>
      </div>
      {data?.universal.map((rule) => (
        <div key={rule.symptom} className="rounded-md bg-slate-50 p-2 text-xs text-slate-600">
          <span className="font-medium">Always on:</span> {rule.symptom}
          {rule.safety && <> — &ldquo;{rule.safety}&rdquo;</>}
        </div>
      ))}
      {rules.map((rule, index) => (
        <div key={index} className="flex flex-col gap-1.5 rounded-md border border-slate-200 p-2">
          <div className="flex items-center gap-2">
            <input
              value={rule.symptom}
              onChange={(e) => update(index, { symptom: e.target.value })}
              disabled={!live || busy}
              placeholder="The situation, e.g. a burst pipe or flooding"
              className={`${INPUT_CLASS} flex-1`}
            />
            {live && (
              <button
                aria-label="Remove this emergency"
                className="rounded p-1 text-slate-500 hover:bg-red-50 hover:text-red-700"
                onClick={() => setRules((prev) => prev.filter((_, i) => i !== index))}
              >
                <Trash2 className="h-4 w-4" />
              </button>
            )}
          </div>
          <textarea
            value={rule.safety ?? ""}
            onChange={(e) => update(index, { safety: e.target.value })}
            disabled={!live || busy}
            rows={2}
            placeholder="Safety instruction the AI reads word for word (optional)"
            className={INPUT_CLASS}
          />
        </div>
      ))}
      {live && (
        <div className="flex flex-wrap items-center gap-2">
          <button
            className="flex items-center gap-1.5 rounded-md border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
            onClick={() => setRules((prev) => [...prev, { symptom: "", safety: "" }])}
          >
            <Plus className="h-3.5 w-3.5" /> Add an emergency
          </button>
          <button
            className="rounded-md bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-700 disabled:opacity-50"
            disabled={busy}
            onClick={() => save(rules.filter((r) => r.symptom.trim()))}
          >
            {busy ? "Saving…" : "Save emergencies"}
          </button>
          {!data?.is_default && (
            <button
              className="rounded-md px-3 py-1.5 text-xs text-slate-600 hover:bg-slate-100"
              disabled={busy}
              onClick={() => save(null)}
            >
              Reset to industry defaults
            </button>
          )}
          {saved && <span className="text-xs text-emerald-600">Saved</span>}
        </div>
      )}
      {error && <p className="text-xs text-red-700">{error}</p>}
    </section>
  );
}

const LIVE_TRANSFER_OPTIONS: { value: LiveTransferMode; label: string }[] = [
  { value: "off", label: "Off: take a message and alert the team" },
  { value: "after_hours", label: "After hours only" },
  { value: "always", label: "Always" },
];

function LiveTransferSection({ live }: { live: boolean }) {
  const [setting, setSetting] = useState<LiveTransferSetting | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.getLiveTransfer().then(setSetting).catch((e) => setError(apiErrorMessage(e)));
  }, []);

  async function choose(mode: LiveTransferMode) {
    setBusy(true);
    setError(null);
    try {
      setSetting(await api.setLiveTransfer(mode));
    } catch (e) {
      setError(apiErrorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="flex flex-col gap-2 text-sm">
      <h3 className="text-sm font-semibold text-slate-800">Put emergency callers through live</h3>
      <p className="text-xs text-slate-500">
        On a phone call, when a caller has an emergency or asks for a person, the AI rings the
        people marked &ldquo;Takes live emergency calls&rdquo;, in list order, up to three, 15 seconds
        each. Whoever picks up hears who&apos;s calling and why, and presses 1 to take it. If nobody
        does, the caller is told the team was alerted and everyone gets an urgent alert.
      </p>
      <select
        value={setting?.mode ?? "off"}
        onChange={(e) => choose(e.target.value as LiveTransferMode)}
        disabled={!live || busy || setting === null}
        className={`${INPUT_CLASS} w-fit`}
      >
        {LIVE_TRANSFER_OPTIONS.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
      {setting && (
        <span className="text-xs text-slate-500">
          {setting.people === 0
            ? "Nobody on the list takes live calls yet."
            : `${setting.people} ${setting.people === 1 ? "person" : "people"} would be rung.`}
        </span>
      )}
      {error && <p className="text-xs text-red-700">{error}</p>}
    </section>
  );
}

/**
 * Texts to customers: test mode (the default) or live.
 *
 * Mirrors app.models.business_sms_test_mode: test mode is on unless
 * settings_json.sms_test_mode is exactly false. In test mode a text meant for a
 * customer (a booking link, a "your booking moved" text) only goes out when the
 * number belongs to someone on the list above, so testers can use fake or
 * borrowed numbers safely. Going live takes a second, deliberate click.
 */
function CustomerTextsSection({
  initialBusiness,
  live,
  onBusinessChange,
}: {
  initialBusiness: Business | null;
  live: boolean;
  onBusinessChange: (business: Business) => void;
}) {
  const sj = initialBusiness?.settings_json ?? {};
  const testMode = sj.sms_test_mode !== false;
  const [confirming, setConfirming] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function setTestMode(next: boolean) {
    setSaving(true);
    setError(null);
    try {
      // PATCH /business replaces settings_json whole, so send the merged dict.
      onBusinessChange(await api.updateBusiness({ settings_json: { ...sj, sms_test_mode: next } }));
      setConfirming(false);
    } catch (err) {
      setError(apiErrorMessage(err));
    } finally {
      setSaving(false);
    }
  }

  return (
    <section className="flex flex-col gap-3 text-sm">
      <h3 className="text-sm font-semibold text-slate-800">Texts to customers</h3>
      {testMode ? (
        <div className="rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-amber-800">
          <p className="font-medium">Test mode: texts to customers are not sent.</p>
          <p className="mt-1 text-xs">
            Booking links and &ldquo;your appointment moved&rdquo; texts only go to people on the
            list above. Every other text is logged, not sent, so it&apos;s safe to test with any
            number.
          </p>
        </div>
      ) : (
        <div className="rounded-md border border-emerald-200 bg-emerald-50 px-4 py-3 text-emerald-800">
          <p className="font-medium">Live: customers get texts.</p>
          <p className="mt-1 text-xs">
            Booking links and &ldquo;your appointment moved&rdquo; texts go to the customer&apos;s
            number. Customers can reply STOP to opt out.
          </p>
        </div>
      )}
      {live && testMode && !confirming && (
        <div>
          <button
            onClick={() => setConfirming(true)}
            className="rounded-md border border-slate-200 px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
          >
            Start texting customers
          </button>
        </div>
      )}
      {live && testMode && confirming && (
        <div className="flex flex-col gap-2 rounded-md border border-slate-200 px-4 py-3">
          <p className="text-slate-700">
            Real customers will get texts from now on, including any test numbers saved on
            contacts. Turn this on only when you&apos;re going live.
          </p>
          <div className="flex gap-2">
            <button
              onClick={() => setTestMode(false)}
              disabled={saving}
              className="rounded-md bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-700 disabled:opacity-50"
            >
              {saving ? "Saving…" : "Yes, text real customers"}
            </button>
            <button
              onClick={() => setConfirming(false)}
              disabled={saving}
              className="rounded-md border border-slate-200 px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
            >
              Cancel
            </button>
          </div>
        </div>
      )}
      {live && !testMode && (
        <div>
          <button
            onClick={() => setTestMode(true)}
            disabled={saving}
            className="rounded-md border border-slate-200 px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            {saving ? "Saving…" : "Switch back to test mode"}
          </button>
        </div>
      )}
      {error && <p className="text-xs text-red-700">{error}</p>}
    </section>
  );
}

export function AlertsTab({
  initialBusiness,
  live,
  onBusinessChange,
}: {
  initialBusiness: Business | null;
  live: boolean;
  onBusinessChange: (business: Business) => void;
}) {
  return (
    <Card>
      <CardHeader>
        <h2 className="text-base font-semibold text-slate-900">Team &amp; alerts</h2>
      </CardHeader>
      <CardContent>
        <div className="flex max-w-2xl flex-col gap-8">
          <AlertListSection live={live} />
          <CustomerTextsSection
            initialBusiness={initialBusiness}
            live={live}
            onBusinessChange={onBusinessChange}
          />
          <EventsSection
            initialBusiness={initialBusiness}
            live={live}
            onBusinessChange={onBusinessChange}
          />
          <EmergencyRulesSection live={live} />
          <LiveTransferSection live={live} />
        </div>
      </CardContent>
    </Card>
  );
}
