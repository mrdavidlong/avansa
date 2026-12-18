"use client";

import { Fragment, useEffect, useState } from "react";
import { useSearchParams } from "next/navigation";

function formatPhone(e164: string): string {
  const digits = e164.replace(/\D/g, "");
  if (digits.length === 11 && digits.startsWith("1")) {
    const d = digits.slice(1);
    return `(${d.slice(0, 3)}) ${d.slice(3, 6)}-${d.slice(6)}`;
  }
  return e164;
}
import { Tabs, TabsList, TabsTrigger, TabsContent } from "@/components/ui/tabs";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import {
  api,
  type Agent,
  type Business,
  type KnowledgeSource,
  type DiscoveredUrl,
  type ServiceCatalogItem,
  type Provider,
  type AvailabilitySlotInput,
} from "@/lib/api";
import { TeamTab } from "./team-tab";
import { AlertsTab } from "./alerts-tab";

const WEEKDAY_LABELS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const WEEKDAY_NAMES = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"];

// How the AI handles scheduling, as one per-business mode. Mirrors
// app.models.BOOKING_MODES on the backend — keep the two in sync.
type BookingMode = "none" | "preferred_time" | "booking_link" | "calendar";
const BOOKING_MODES: BookingMode[] = ["none", "preferred_time", "booking_link", "calendar"];
const BOOKING_MODE_OPTIONS: { value: BookingMode; title: string; desc: string }[] = [
  {
    value: "none",
    title: "No booking",
    desc: "The AI just takes the request and your team follows up. It won't ask for a preferred time or offer slots.",
  },
  {
    value: "preferred_time",
    title: "Capture preferred time",
    desc: "The AI asks when the customer would like to come in and saves it as a lead for you to confirm. No calendar.",
  },
  {
    value: "booking_link",
    title: "Send a booking link",
    desc: "The AI shares your scheduling link (Calendly, your site, etc.) so customers pick a time themselves — shown right in web chat, and sent as a text message on phone calls.",
  },
  {
    value: "calendar",
    title: "Book on a calendar",
    desc: "The AI offers real appointment slots and books them — on the built-in scheduler, optionally synced to Google Calendar.",
  },
];
// Longest price note the API accepts (PriceNote in api/app/schemas).
const PRICE_NOTE_MAX_LENGTH = 200;
const DEFAULT_OPEN_TIME = "09:00";
const DEFAULT_CLOSE_TIME = "17:00";
const DEFAULT_TIMEZONE = "America/Los_Angeles";
const TIMEZONE_OPTIONS = [
  "America/Los_Angeles",
  "America/Denver",
  "America/Chicago",
  "America/New_York",
  "America/Phoenix",
  "America/Anchorage",
  "Pacific/Honolulu",
  "UTC",
];

// ── Shared sync helper ─────────────────────────────────────────────────────

// Module-level so every save handler in this tab shares one timer/promise.
// Rapid saves across tabs (service edit + profile save + voice-agent save…)
// coalesce into a single Vapi deploy. Without this, each save fires its own
// deploy and concurrent ones can race the DB-vs-Vapi state.
const VAPI_DEBOUNCE_MS = 2000;
let _vapiTimer: ReturnType<typeof setTimeout> | null = null;
let _vapiPending: Promise<string> | null = null;
let _vapiResolve: ((v: string) => void) | null = null;
let _vapiReject: ((e: unknown) => void) | null = null;

async function syncToVapi(): Promise<string> {
  // Every caller awaits the same promise — only one underlying API call fires
  // per debounce window, but every caller sees the deployed_at result.
  if (!_vapiPending) {
    _vapiPending = new Promise<string>((res, rej) => {
      _vapiResolve = res;
      _vapiReject = rej;
    });
  }
  if (_vapiTimer) clearTimeout(_vapiTimer);
  _vapiTimer = setTimeout(async () => {
    const resolve = _vapiResolve;
    const reject = _vapiReject;
    _vapiTimer = null;
    _vapiPending = null;
    _vapiResolve = null;
    _vapiReject = null;
    try {
      const result = await api.deployToVapi();
      resolve?.(result.deployed_at);
    } catch (err) {
      reject?.(err);
    }
  }, VAPI_DEBOUNCE_MS);
  return _vapiPending;
}

// ── Root ───────────────────────────────────────────────────────────────────

interface Props {
  initialBusiness: Business | null;
  initialServices: ServiceCatalogItem[];
  initialProviders: Provider[];
  initialAgent: Agent | null;
  live: boolean;
}

const VALID_TABS = [
  "services",
  "availability",
  "profile",
  "team",
  "concierge",
  "knowledge",
  "notifications",
];

export function SettingsTabs({
  initialBusiness,
  initialServices,
  initialProviders,
  initialAgent,
  live,
}: Props) {
  const searchParams = useSearchParams();
  const tabParam = searchParams.get("tab") ?? "";
  const defaultTab = VALID_TABS.includes(tabParam) ? tabParam : "profile";

  const [business, setBusiness] = useState<Business | null>(initialBusiness);
  const [services, setServices] = useState<ServiceCatalogItem[]>(initialServices);
  const [providers, setProviders] = useState<Provider[]>(initialProviders);
  const [agent, setAgent] = useState<Agent | null>(initialAgent);
  const [voiceAgentEnabled, setVoiceAgentEnabled] = useState(initialAgent?.voice_agent_enabled ?? false);

  return (
    <Tabs defaultValue={defaultTab}>
      <TabsList>
        <TabsTrigger value="profile">Business Profile</TabsTrigger>
        <TabsTrigger value="services">Services &amp; Pricing</TabsTrigger>
        <TabsTrigger value="team">Team</TabsTrigger>
        <TabsTrigger value="concierge">Concierge Agent</TabsTrigger>
        <TabsTrigger value="knowledge">Knowledge</TabsTrigger>
        <TabsTrigger value="availability">Appointment Booking</TabsTrigger>
        <TabsTrigger value="notifications">Team &amp; alerts</TabsTrigger>
      </TabsList>
      <TabsContent value="profile">
        <ProfileTab
          initialBusiness={business}
          voiceAgentEnabled={voiceAgentEnabled}
          live={live}
          onBusinessChange={setBusiness}
        />
      </TabsContent>
      <TabsContent value="services">
        <ServicesTab
          initialServices={services}
          providers={providers}
          voiceAgentEnabled={voiceAgentEnabled}
          live={live}
          onServicesChange={setServices}
        />
      </TabsContent>
      <TabsContent value="knowledge">
        <KnowledgeTab live={live} />
      </TabsContent>
      <TabsContent value="availability">
        <AvailabilityTab
          initialProviders={providers}
          initialBusiness={business}
          voiceAgentEnabled={voiceAgentEnabled}
          live={live}
          onProvidersChange={setProviders}
          onBusinessChange={setBusiness}
        />
      </TabsContent>
      <TabsContent value="team">
        <TeamTab />
      </TabsContent>
      <TabsContent value="notifications">
        <AlertsTab initialBusiness={business} live={live} onBusinessChange={setBusiness} />
      </TabsContent>
      <TabsContent value="concierge">
        <VoiceAgentTab
          initialBusiness={business}
          initialAgent={agent}
          voiceAgentEnabled={voiceAgentEnabled}
          onAgentEnabledChange={setVoiceAgentEnabled}
          onAgentChange={setAgent}
          onBusinessChange={setBusiness}
          live={live}
        />
      </TabsContent>
    </Tabs>
  );
}

// ── Services tab ───────────────────────────────────────────────────────────

// "dry_eye" → "dry eye": the API stores skill tags with underscores
// (normalize_skill_tag), and owners read and type them as plain words.
function skillLabel(skill: string): string {
  return skill.replace(/_/g, " ");
}

// Toggle chips for a service's required skills. Options are the skills the
// business's staff already list, so an owner can only require something
// someone can actually do. A skill already required but no longer held by
// anyone still shows (amber) so it can be removed.
function SkillPicker({
  options,
  selected,
  onChange,
}: {
  options: string[];
  selected: string[];
  onChange: (skills: string[]) => void;
}) {
  const choices = [...options, ...selected.filter((s) => !options.includes(s))];
  if (choices.length === 0) {
    return (
      <span className="text-xs text-slate-400">
        Anyone (add staff skills under Appointment Booking to restrict)
      </span>
    );
  }
  return (
    <div className="flex flex-wrap gap-1.5">
      {choices.map((skill) => {
        const on = selected.includes(skill);
        const orphaned = !options.includes(skill);
        return (
          <button
            key={skill}
            type="button"
            onClick={() =>
              onChange(on ? selected.filter((s) => s !== skill) : [...selected, skill])
            }
            className={
              "rounded-full border px-2 py-0.5 text-xs " +
              (on
                ? orphaned
                  ? "border-amber-300 bg-amber-50 text-amber-800"
                  : "border-slate-900 bg-slate-900 text-white"
                : "border-slate-200 text-slate-600 hover:bg-slate-100")
            }
          >
            {skillLabel(skill)}
          </button>
        );
      })}
    </div>
  );
}

function ServicesTab({
  initialServices,
  providers,
  voiceAgentEnabled,
  live,
  onServicesChange,
}: {
  initialServices: ServiceCatalogItem[];
  providers: Provider[];
  voiceAgentEnabled: boolean;
  live: boolean;
  onServicesChange: (services: ServiceCatalogItem[]) => void;
}) {
  // Every skill any staff member lists, alphabetized — the picker's options.
  const skillOptions = Array.from(new Set(providers.flatMap((p) => p.skills))).sort();
  // Names of staff who have all of a service's required skills, mirroring the
  // backend rule (provider_can_perform) so the table can warn when nobody does.
  function qualifiedStaff(required: string[]): string[] {
    return providers
      .filter((p) => required.every((skill) => p.skills.includes(skill)))
      .map((p) => p.name);
  }
  const [services, setServices] = useState<ServiceCatalogItem[]>(initialServices);
  const [saving, setSaving] = useState<string | null>(null);
  const [synced, setSynced] = useState(false);
  const [editId, setEditId] = useState<string | null>(null);
  const [editName, setEditName] = useState("");
  const [editDuration, setEditDuration] = useState(60);
  const [editMin, setEditMin] = useState("");
  const [editMax, setEditMax] = useState("");
  const [editNote, setEditNote] = useState("");
  const [editSkills, setEditSkills] = useState<string[]>([]);
  const [showAdd, setShowAdd] = useState(false);
  const [newName, setNewName] = useState("");
  const [newDuration, setNewDuration] = useState(60);
  const [newMin, setNewMin] = useState("");
  const [newMax, setNewMax] = useState("");
  const [newNote, setNewNote] = useState("");
  const [newSkills, setNewSkills] = useState<string[]>([]);

  function startEdit(svc: ServiceCatalogItem) {
    setEditId(svc.id);
    setEditName(svc.name);
    setEditDuration(svc.duration_min);
    setEditMin(svc.price_range_min?.toString() ?? "");
    setEditMax(svc.price_range_max?.toString() ?? "");
    setEditNote(svc.price_note ?? "");
    setEditSkills(svc.required_skills_json ?? []);
  }

  async function afterMutation() {
    if (voiceAgentEnabled) {
      await syncToVapi();
      setSynced(true);
      setTimeout(() => setSynced(false), 3000);
    }
  }

  async function saveEdit(id: string) {
    setSaving(id);
    try {
      const updated = await api.updateService(id, {
        name: editName,
        duration_min: editDuration,
        price_range_min: editMin ? parseFloat(editMin) : null,
        price_range_max: editMax ? parseFloat(editMax) : null,
        price_note: editNote.trim() || null,
        required_skills_json: editSkills,
      });
      setServices((prev) => {
        const next = prev.map((s) => (s.id === id ? updated : s));
        onServicesChange(next);
        return next;
      });
      setEditId(null);
      await afterMutation();
    } finally {
      setSaving(null);
    }
  }

  async function deleteService(id: string) {
    setSaving(id);
    try {
      await api.deleteService(id);
      setServices((prev) => {
        const next = prev.filter((s) => s.id !== id);
        onServicesChange(next);
        return next;
      });
      await afterMutation();
    } finally {
      setSaving(null);
    }
  }

  async function addService() {
    if (!newName.trim()) return;
    setSaving("new");
    try {
      const created = await api.createService({
        name: newName,
        duration_min: newDuration,
        price_range_min: newMin ? parseFloat(newMin) : null,
        price_range_max: newMax ? parseFloat(newMax) : null,
        price_note: newNote.trim() || null,
        required_skills_json: newSkills,
      });
      setServices((prev) => {
        const next = [...prev, created];
        onServicesChange(next);
        return next;
      });
      setNewName("");
      setNewDuration(60);
      setNewMin("");
      setNewMax("");
      setNewNote("");
      setNewSkills([]);
      setShowAdd(false);
      await afterMutation();
    } finally {
      setSaving(null);
    }
  }

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center justify-between">
          <h2 className="text-base font-semibold text-slate-900">Services &amp; Pricing</h2>
          <div className="flex items-center gap-3">
            {synced && <span className="text-xs text-emerald-600">AI updated</span>}
            {live && (
              <button
                onClick={() => setShowAdd(true)}
                className="rounded-md bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-700"
              >
                + Add service
              </button>
            )}
          </div>
        </div>
        <p className="mt-1 text-xs text-slate-500">
          Each service&apos;s duration sets how long the appointment blocks on the
          calendar when booking mode is &ldquo;Book on a calendar.&rdquo; &ldquo;Who can
          do it&rdquo; limits which staff the AI books: only people with every selected
          skill. Leave it empty and anyone can. If a price isn&apos;t the whole cost, say
          what it covers (for example &ldquo;diagnostic visit only; parts and labor quoted
          on site&rdquo;) and the AI will tell customers whenever it gives that price.
        </p>
      </CardHeader>
      <CardContent className="p-0">
        <table className="w-full text-sm">
          <thead className="bg-slate-50 text-left text-xs uppercase tracking-wide text-slate-500">
            <tr>
              <th className="px-5 py-3 font-medium">Name</th>
              <th className="px-5 py-3 font-medium">Duration</th>
              <th className="px-5 py-3 font-medium">Price range</th>
              <th className="px-5 py-3 font-medium">Who can do it</th>
              <th className="px-5 py-3 font-medium"></th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {services.map((svc) =>
              editId === svc.id ? (
                <tr key={svc.id} className="bg-slate-50">
                  <td className="px-5 py-2">
                    <input
                      value={editName}
                      onChange={(e) => setEditName(e.target.value)}
                      className="w-full rounded border border-slate-300 px-2 py-1 text-sm"
                    />
                  </td>
                  <td className="px-5 py-2 whitespace-nowrap">
                    <input
                      type="number"
                      value={editDuration}
                      onChange={(e) => setEditDuration(parseInt(e.target.value))}
                      className="w-16 rounded border border-slate-300 px-2 py-1 text-sm"
                    />{" "}
                    min
                  </td>
                  <td className="px-5 py-2">
                    <div className="flex items-center gap-1.5">
                      <span className="text-slate-500">$</span>
                      <input
                        type="number"
                        value={editMin}
                        onChange={(e) => setEditMin(e.target.value)}
                        placeholder="Min"
                        className="w-20 rounded border border-slate-300 px-2 py-1 text-sm"
                      />
                      <span className="text-slate-400">–</span>
                      <input
                        type="number"
                        value={editMax}
                        onChange={(e) => setEditMax(e.target.value)}
                        placeholder="Max"
                        className="w-20 rounded border border-slate-300 px-2 py-1 text-sm"
                      />
                    </div>
                    <textarea
                      rows={2}
                      value={editNote}
                      onChange={(e) => setEditNote(e.target.value)}
                      maxLength={PRICE_NOTE_MAX_LENGTH}
                      placeholder="What it covers (optional)"
                      aria-label="What the price covers"
                      className="mt-1.5 w-full min-w-[14rem] rounded border border-slate-300 px-2 py-1 text-sm"
                    />
                  </td>
                  <td className="px-5 py-2">
                    <SkillPicker
                      options={skillOptions}
                      selected={editSkills}
                      onChange={setEditSkills}
                    />
                  </td>
                  <td className="px-5 py-2">
                    <div className="flex gap-2">
                      <button
                        onClick={() => saveEdit(svc.id)}
                        disabled={saving === svc.id}
                        className="rounded bg-emerald-600 px-3 py-1 text-xs font-medium text-white hover:bg-emerald-700 disabled:opacity-50"
                      >
                        {saving === svc.id ? "Saving…" : "Save"}
                      </button>
                      <button
                        onClick={() => setEditId(null)}
                        className="rounded border border-slate-200 px-3 py-1 text-xs text-slate-600 hover:bg-slate-100"
                      >
                        Cancel
                      </button>
                    </div>
                  </td>
                </tr>
              ) : (
                <tr key={svc.id} className="hover:bg-slate-50">
                  <td className="px-5 py-3 font-medium text-slate-800">{svc.name}</td>
                  <td className="px-5 py-3 text-slate-600">{svc.duration_min} min</td>
                  <td className="px-5 py-3 text-slate-600">
                    {svc.price_range_min != null && svc.price_range_max != null
                      ? `$${svc.price_range_min}–$${svc.price_range_max}`
                      : "—"}
                    {svc.price_note && (
                      <div className="mt-0.5 text-xs text-slate-500">{svc.price_note}</div>
                    )}
                  </td>
                  <td className="px-5 py-3 text-slate-600">
                    {(svc.required_skills_json ?? []).length === 0 ? (
                      "Anyone"
                    ) : qualifiedStaff(svc.required_skills_json).length === 0 ? (
                      <span className="text-amber-700">
                        No staff has {svc.required_skills_json.map(skillLabel).join(" + ")}, so
                        the AI can&apos;t book this
                      </span>
                    ) : (
                      qualifiedStaff(svc.required_skills_json).join(", ")
                    )}
                  </td>
                  <td className="px-5 py-3">
                    {live && (
                      <div className="flex gap-3">
                        <button
                          onClick={() => startEdit(svc)}
                          className="text-xs text-slate-400 hover:text-slate-700 underline underline-offset-2"
                        >
                          Edit
                        </button>
                        <button
                          onClick={() => deleteService(svc.id)}
                          disabled={saving === svc.id}
                          className="text-xs text-rose-400 hover:text-rose-700 underline underline-offset-2 disabled:opacity-50"
                        >
                          Delete
                        </button>
                      </div>
                    )}
                  </td>
                </tr>
              )
            )}

            {showAdd && (
              <tr className="bg-emerald-50">
                <td className="px-5 py-2">
                  <input
                    value={newName}
                    onChange={(e) => setNewName(e.target.value)}
                    placeholder="Service name"
                    className="w-full rounded border border-slate-300 px-2 py-1 text-sm"
                    autoFocus
                  />
                </td>
                <td className="px-5 py-2 whitespace-nowrap">
                  <input
                    type="number"
                    value={newDuration}
                    onChange={(e) => setNewDuration(parseInt(e.target.value))}
                    className="w-16 rounded border border-slate-300 px-2 py-1 text-sm"
                  />{" "}
                  min
                </td>
                <td className="px-5 py-2">
                  <div className="flex items-center gap-1.5">
                    <span className="text-slate-500">$</span>
                    <input
                      type="number"
                      value={newMin}
                      onChange={(e) => setNewMin(e.target.value)}
                      placeholder="Min"
                      className="w-20 rounded border border-slate-300 px-2 py-1 text-sm"
                    />
                    <span className="text-slate-400">–</span>
                    <input
                      type="number"
                      value={newMax}
                      onChange={(e) => setNewMax(e.target.value)}
                      placeholder="Max"
                      className="w-20 rounded border border-slate-300 px-2 py-1 text-sm"
                    />
                  </div>
                  <textarea
                    rows={2}
                    value={newNote}
                    onChange={(e) => setNewNote(e.target.value)}
                    maxLength={PRICE_NOTE_MAX_LENGTH}
                    placeholder="What it covers (optional)"
                    aria-label="What the price covers"
                    className="mt-1.5 w-full min-w-[14rem] rounded border border-slate-300 px-2 py-1 text-sm"
                  />
                </td>
                <td className="px-5 py-2">
                  <SkillPicker options={skillOptions} selected={newSkills} onChange={setNewSkills} />
                </td>
                <td className="px-5 py-2">
                  <div className="flex gap-2">
                    <button
                      onClick={addService}
                      disabled={saving === "new" || !newName.trim()}
                      className="rounded bg-emerald-600 px-3 py-1 text-xs font-medium text-white hover:bg-emerald-700 disabled:opacity-50"
                    >
                      {saving === "new" ? "Adding…" : "Add"}
                    </button>
                    <button
                      onClick={() => setShowAdd(false)}
                      className="rounded border border-slate-200 px-3 py-1 text-xs text-slate-600 hover:bg-slate-100"
                    >
                      Cancel
                    </button>
                  </div>
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </CardContent>
    </Card>
  );
}

// ── Availability tab ───────────────────────────────────────────────────────

type TimeRange = { start: string; end: string };
// Each weekday maps to a list of time ranges; an empty list means "day off".
// Multiple ranges model split schedules (e.g. 9–12 + 1–5 with a lunch gap).
type Schedule = Record<number, TimeRange[]>;

function buildSchedule(provider: Provider): Schedule {
  const sched: Schedule = {};
  for (let d = 0; d < 7; d++) sched[d] = [];
  for (const slot of provider.availability) {
    sched[slot.weekday].push({
      start: slot.start_time.slice(0, 5),
      end: slot.end_time.slice(0, 5),
    });
  }
  // Stable display order: sort each day's ranges by start time.
  for (let d = 0; d < 7; d++) sched[d].sort((a, b) => a.start.localeCompare(b.start));
  return sched;
}

function AvailabilityTab({
  initialProviders,
  initialBusiness,
  voiceAgentEnabled,
  live,
  onProvidersChange,
  onBusinessChange,
}: {
  initialProviders: Provider[];
  initialBusiness: Business | null;
  voiceAgentEnabled: boolean;
  live: boolean;
  onProvidersChange: (providers: Provider[]) => void;
  onBusinessChange: (business: Business) => void;
}) {
  const [schedules, setSchedules] = useState<Record<string, Schedule>>(
    Object.fromEntries(initialProviders.map((p) => [p.id, buildSchedule(p)]))
  );
  const [saving, setSaving] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  // Each staff member's skills as the owner types them: comma-separated text
  // keyed by provider id. Saved with the schedule; services can require them.
  const [skillsText, setSkillsText] = useState<Record<string, string>>(
    Object.fromEntries(initialProviders.map((p) => [p.id, p.skills.map(skillLabel).join(", ")]))
  );

  // Booking mode — single source of truth for how the AI handles scheduling.
  // Maps 1:1 to the radio options below. New businesses default to "none".
  const bookingModeInitial = ((): BookingMode => {
    const sj = (initialBusiness?.settings_json ?? {}) as Record<string, unknown>;
    const m = sj.booking_mode;
    return BOOKING_MODES.includes(m as BookingMode) ? (m as BookingMode) : "none";
  })();
  const [bookingMode, setBookingMode] = useState<BookingMode>(bookingModeInitial);
  // Booking link URL used only by the booking_link mode.
  const [smsUrl, setSmsUrl] = useState(
    ((initialBusiness?.settings_json ?? {}) as Record<string, unknown>).booking_link_url as string ?? ""
  );
  // Gap-between-appointments minutes (calendar mode) — padding reserved around
  // each booking so back-to-back slots aren't offered. Defaults to 0 (no gap).
  const [appointmentGap, setAppointmentGap] = useState(
    String(((initialBusiness?.settings_json ?? {}) as Record<string, unknown>).appointment_gap_min ?? 0)
  );
  // Whether new Google Calendar bookings get a Google Meet video link. Only
  // meaningful once Google Calendar is connected (Meet rooms are minted by
  // Google), so the checkbox is shown under the Calendar connection card.
  // Defaults to false.
  const [videoMeetingEnabled, setVideoMeetingEnabled] = useState(
    Boolean(((initialBusiness?.settings_json ?? {}) as Record<string, unknown>).video_meeting_enabled)
  );
  const [savingMode, setSavingMode] = useState(false);
  const [modeSaved, setModeSaved] = useState(false);
  const [modeError, setModeError] = useState("");

  // Google Calendar connection drives the calendar sub-choice (native vs native
  // + Google). The Integration row is the source of truth — selecting "Native +
  // Google" launches OAuth; "Native" disconnects. We just reflect/trigger it.
  const [googleConnected, setGoogleConnected] = useState(false);
  const [googleLoading, setGoogleLoading] = useState(true);
  const [googleBusy, setGoogleBusy] = useState(false);
  const [showDisconnectConfirm, setShowDisconnectConfirm] = useState(false);
  const [toast, setToast] = useState<string | null>(null);
  useEffect(() => {
    if (!live) {
      setGoogleLoading(false);
      return;
    }
    api
      .listIntegrations()
      .then((rows) => setGoogleConnected(rows.some((i) => i.provider === "google_calendar")))
      .catch(() => {})
      .finally(() => setGoogleLoading(false));
  }, [live]);

  // Show a success toast when Google redirects back here after OAuth
  // (callback lands on /settings?tab=availability&connected=1).
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (params.get("connected") === "1") {
      setToast("Google Calendar connected. New bookings will sync automatically.");
      const url = new URL(window.location.href);
      url.searchParams.delete("connected");
      window.history.replaceState({}, "", url.toString());
      api
        .listIntegrations()
        .then((rows) => setGoogleConnected(rows.some((i) => i.provider === "google_calendar")))
        .catch(() => {});
    }
  }, []);

  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(null), 5000);
    return () => clearTimeout(t);
  }, [toast]);

  async function saveBookingMode() {
    if (!live || !initialBusiness) return;
    const trimmed = smsUrl.trim();
    if (bookingMode === "booking_link" && !/^https?:\/\/.+/i.test(trimmed)) {
      setModeError("Enter a valid booking link starting with http:// or https://");
      return;
    }
    const gapMin = Number(appointmentGap);
    if (
      bookingMode === "calendar" &&
      (!Number.isInteger(gapMin) || gapMin < 0)
    ) {
      setModeError("Gap between appointments must be a whole number of minutes (0 or more).");
      return;
    }
    setModeError("");
    setSavingMode(true);
    try {
      const settings_json: Record<string, unknown> = {
        ...(initialBusiness.settings_json ?? {}),
        booking_mode: bookingMode,
      };
      if (bookingMode === "booking_link") settings_json.booking_link_url = trimmed;
      if (bookingMode === "calendar") {
        settings_json.appointment_gap_min = gapMin;
        settings_json.video_meeting_enabled = videoMeetingEnabled;
      }
      const updated = await api.updateBusiness({ settings_json });
      onBusinessChange(updated);
      // The Vapi assistant exposes a different tool set per mode; resync so the
      // voice agent matches.
      if (voiceAgentEnabled) await syncToVapi();
      setModeSaved(true);
      setTimeout(() => setModeSaved(false), 2500);
    } finally {
      setSavingMode(false);
    }
  }

  async function connectGoogle() {
    setGoogleBusy(true);
    try {
      const { url } = await api.getGoogleAuthUrl();
      window.location.href = url;
    } catch {
      setGoogleBusy(false);
    }
  }

  async function disconnectGoogle() {
    setGoogleBusy(true);
    try {
      await api.disconnectGoogle();
      setGoogleConnected(false);
      setShowDisconnectConfirm(false);
      setToast("Google Calendar disconnected.");
    } finally {
      setGoogleBusy(false);
    }
  }

  async function saveProvider(providerId: string) {
    setSaving(providerId);
    const sched = schedules[providerId];
    const slots: AvailabilitySlotInput[] = [];
    for (let d = 0; d < 7; d++) {
      for (const r of sched[d]) {
        // Guard against inverted ranges; the backend tolerates overlaps.
        if (r.start < r.end) slots.push({ weekday: d, start_time: r.start, end_time: r.end });
      }
    }
    const typedSkills = (skillsText[providerId] ?? "").split(",");
    try {
      const [availability, skills] = await Promise.all([
        api.replaceProviderAvailability(providerId, slots),
        api.replaceProviderSkills(providerId, typedSkills),
      ]);
      onProvidersChange(
        initialProviders.map((provider) =>
          provider.id === providerId ? { ...provider, availability, skills } : provider
        )
      );
      // Show the cleaned form (trimmed, lowercased, no repeats) the API saved.
      setSkillsText((prev) => ({ ...prev, [providerId]: skills.map(skillLabel).join(", ") }));
      setSaved(providerId);
      setTimeout(() => setSaved(null), 2000);
    } finally {
      setSaving(null);
    }
  }

  function toggle(providerId: string, day: number) {
    setSchedules((prev) => ({
      ...prev,
      [providerId]: {
        ...prev[providerId],
        // Off → on seeds one default range; on → off clears all ranges.
        [day]: prev[providerId][day].length ? [] : [{ start: "08:00", end: "17:00" }],
      },
    }));
  }

  function setTime(
    providerId: string,
    day: number,
    index: number,
    field: "start" | "end",
    value: string
  ) {
    setSchedules((prev) => ({
      ...prev,
      [providerId]: {
        ...prev[providerId],
        [day]: prev[providerId][day].map((r, i) =>
          i === index ? { ...r, [field]: value } : r
        ),
      },
    }));
  }

  function addRange(providerId: string, day: number) {
    setSchedules((prev) => ({
      ...prev,
      [providerId]: {
        ...prev[providerId],
        [day]: [...prev[providerId][day], { start: "18:00", end: "19:00" }],
      },
    }));
  }

  function removeRange(providerId: string, day: number, index: number) {
    setSchedules((prev) => ({
      ...prev,
      [providerId]: {
        ...prev[providerId],
        [day]: prev[providerId][day].filter((_, i) => i !== index),
      },
    }));
  }

  return (
    <div className="space-y-6">
      {toast && (
        <div className="rounded-md border border-emerald-200 bg-emerald-50 px-4 py-2 text-xs text-emerald-700">
          {toast}
        </div>
      )}
      <Card>
        <CardHeader>
          <div className="flex items-center justify-between">
            <h2 className="text-base font-semibold text-slate-900">Booking mode</h2>
            {modeSaved && <span className="text-xs text-emerald-600">Saved</span>}
          </div>
        </CardHeader>
        <CardContent>
          <p className="mb-4 text-sm text-slate-500">
            Choose how the AI receptionist helps customers schedule.
          </p>
          <div className="space-y-2">
            {BOOKING_MODE_OPTIONS.map((opt) => (
              <label
                key={opt.value}
                className="flex cursor-pointer items-start gap-3 rounded-md border border-slate-200 p-3 hover:bg-slate-50"
              >
                <input
                  type="radio"
                  name="booking_mode"
                  checked={bookingMode === opt.value}
                  onChange={() => {
                    setModeError("");
                    setBookingMode(opt.value);
                  }}
                  disabled={!live || savingMode}
                  className="mt-1 border-slate-300"
                />
                <div className="text-sm">
                  <div className="font-medium text-slate-800">{opt.title}</div>
                  <div className="mt-1 text-slate-500">{opt.desc}</div>

                  {/* booking_link: the owner's scheduling URL + a live message preview. */}
                  {opt.value === "booking_link" && bookingMode === "booking_link" && (
                    <div className="mt-3 flex max-w-lg flex-col gap-3">
                      <label className="flex flex-col gap-1.5">
                        <span className="font-medium text-slate-600">Booking link URL</span>
                        <input
                          value={smsUrl}
                          onChange={(e) => setSmsUrl(e.target.value)}
                          disabled={!live}
                          placeholder="https://calendly.com/your-business"
                          className="rounded-md border border-slate-200 px-3 py-2 disabled:bg-slate-50 disabled:text-slate-400"
                        />
                        {modeError && <span className="text-xs text-rose-600">{modeError}</span>}
                      </label>
                      <div className="rounded-md border border-slate-200 bg-slate-50 px-3 py-2 text-xs text-slate-500">
                        <span className="font-medium text-slate-600">Text message preview (phone calls) · </span>
                        Hi [name], it&apos;s {initialBusiness?.name ?? "your business"}. Book your
                        appointment here: {smsUrl.trim() || "[your link]"} Reply STOP to opt out.
                        <span className="mt-1 block text-slate-400">In web chat, the AI shares this link directly in the conversation — no text message.</span>
                      </div>
                    </div>
                  )}
                </div>
              </label>
            ))}

            {/* Calendar config nested directly under the "Book on a calendar"
                option (the last radio). Rendered as a sibling of the labels —
                not inside one — so its controls don't retrigger the radio. */}
            {bookingMode === "calendar" && (
              <div className="ml-7 space-y-4">
                {/* Google Calendar connection */}
                <div className="rounded-md border border-slate-200 p-4">
                  <div className="text-sm font-medium text-slate-800">Calendar</div>
                  {googleLoading ? (
                    <span className="text-xs text-slate-400">Checking Google Calendar…</span>
                  ) : (
                    <div className="mt-2 flex max-w-lg flex-col gap-2">
                      <div className="text-sm text-slate-500">
                        {googleConnected
                          ? "Native scheduler + Google Calendar — new bookings sync to your Google Calendar."
                          : "Native scheduler — bookings live in Avansa. Connect Google Calendar to also sync them there."}
                      </div>
                      {live &&
                        (googleConnected ? (
                          <button
                            type="button"
                            onClick={() => setShowDisconnectConfirm(true)}
                            disabled={googleBusy}
                            className="w-fit rounded-md border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-600 hover:bg-slate-50 disabled:opacity-50"
                          >
                            Disconnect Google Calendar
                          </button>
                        ) : (
                          <button
                            type="button"
                            onClick={connectGoogle}
                            disabled={googleBusy}
                            className="w-fit rounded-md border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-600 hover:bg-slate-50 disabled:opacity-50"
                          >
                            {googleBusy ? "Redirecting…" : "Connect Google Calendar"}
                          </button>
                        ))}
                      {/* Video meeting toggle — only relevant once Google
                          Calendar is connected, since Google mints the Meet
                          room when it creates the event. Saved with the booking
                          mode via the Save button below. */}
                      {googleConnected && (
                        <label className="mt-1 flex items-start gap-2 text-sm">
                          <input
                            type="checkbox"
                            checked={videoMeetingEnabled}
                            onChange={(e) => setVideoMeetingEnabled(e.target.checked)}
                            disabled={!live}
                            className="mt-0.5"
                          />
                          <span>
                            <span className="font-medium text-slate-800">Enable video meeting</span>
                            <span className="block text-slate-500">
                              Add a Google Meet link to every new booking. The link
                              appears on the calendar event and the booking details.
                            </span>
                          </span>
                        </label>
                      )}
                    </div>
                  )}
                </div>

                {/* Gap between appointments — padding reserved around each
                    booking so the AI never offers back-to-back slots. Saved
                    with the booking mode. */}
                <div className="rounded-md border border-slate-200 p-4">
                  <label className="flex flex-col gap-1.5 text-sm">
                    <span className="font-medium text-slate-800">
                      Gap between appointments
                    </span>
                    <span className="text-slate-500">
                      Padding reserved around every booking so back-to-back slots
                      aren&apos;t offered. Set to 0 for in-office appointments.
                    </span>
                    <div className="mt-1 flex items-center gap-2">
                      <input
                        type="number"
                        min={0}
                        step={5}
                        value={appointmentGap}
                        onChange={(e) => {
                          setModeError("");
                          setAppointmentGap(e.target.value);
                        }}
                        disabled={!live}
                        className="w-24 rounded-md border border-slate-200 px-3 py-2 disabled:bg-slate-50 disabled:text-slate-400"
                      />
                      <span className="text-slate-500">minutes</span>
                    </div>
                    {modeError && <span className="text-xs text-rose-600">{modeError}</span>}
                  </label>
                </div>

                {/* Per-provider weekly schedules */}
                {initialProviders.map((provider) => (
                  <div key={provider.id} className="rounded-md border border-slate-200 p-4">
                    <div className="flex items-center justify-between">
                      <h3 className="text-sm font-semibold text-slate-900">{provider.name}</h3>
                      {live && (
                        <div className="flex items-center gap-3">
                          {saved === provider.id && (
                            <span className="text-xs text-emerald-600">Saved</span>
                          )}
                          <button
                            onClick={() => saveProvider(provider.id)}
                            disabled={saving === provider.id}
                            className="rounded-md bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-700 disabled:opacity-50"
                          >
                            {saving === provider.id ? "Saving…" : "Save"}
                          </button>
                        </div>
                      )}
                    </div>
                    <label className="mt-3 flex flex-col gap-1 text-sm">
                      <span className="text-xs font-medium text-slate-600">
                        Skills (comma-separated, e.g. &ldquo;dry eye, glaucoma&rdquo;)
                      </span>
                      <input
                        value={skillsText[provider.id] ?? ""}
                        onChange={(e) =>
                          setSkillsText((prev) => ({ ...prev, [provider.id]: e.target.value }))
                        }
                        disabled={!live}
                        placeholder="None yet"
                        className="rounded border border-slate-200 px-2 py-1 text-sm disabled:bg-slate-50 disabled:text-slate-400"
                      />
                      <span className="text-xs text-slate-400">
                        Services can require these under Services &amp; Pricing.
                      </span>
                    </label>
                    <div className="mt-3 space-y-3">
                      {WEEKDAY_LABELS.map((label, dayIndex) => {
                        const ranges = schedules[provider.id]?.[dayIndex] ?? [];
                        const on = ranges.length > 0;
                        return (
                          <div key={dayIndex} className="flex gap-4 text-sm">
                            <label className="mt-1 flex w-28 shrink-0 items-center gap-2">
                              <input
                                type="checkbox"
                                checked={on}
                                onChange={() => live && toggle(provider.id, dayIndex)}
                                disabled={!live}
                                className="rounded border-slate-300"
                              />
                              <span className={on ? "font-medium text-slate-800" : "text-slate-400"}>
                                {label}
                              </span>
                            </label>
                            {on ? (
                              <div className="flex flex-col gap-2">
                                {ranges.map((r, rangeIndex) => (
                                  <div key={rangeIndex} className="flex items-center gap-2">
                                    <input
                                      type="time"
                                      value={r.start}
                                      onChange={(e) =>
                                        setTime(provider.id, dayIndex, rangeIndex, "start", e.target.value)
                                      }
                                      disabled={!live}
                                      className="rounded border border-slate-200 px-2 py-1 text-sm disabled:bg-slate-50 disabled:text-slate-400"
                                    />
                                    <span className="text-slate-400">–</span>
                                    <input
                                      type="time"
                                      value={r.end}
                                      onChange={(e) =>
                                        setTime(provider.id, dayIndex, rangeIndex, "end", e.target.value)
                                      }
                                      disabled={!live}
                                      className="rounded border border-slate-200 px-2 py-1 text-sm disabled:bg-slate-50 disabled:text-slate-400"
                                    />
                                    {live && (
                                      <button
                                        type="button"
                                        onClick={() => removeRange(provider.id, dayIndex, rangeIndex)}
                                        aria-label="Remove time period"
                                        className="rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-600"
                                      >
                                        ✕
                                      </button>
                                    )}
                                    {/* "Add another period to this day" on the last range row */}
                                    {live && rangeIndex === ranges.length - 1 && (
                                      <button
                                        type="button"
                                        onClick={() => addRange(provider.id, dayIndex)}
                                        className="rounded px-2 py-1 text-xs font-medium text-slate-500 hover:bg-slate-100 hover:text-slate-700"
                                      >
                                        + Add hours
                                      </button>
                                    )}
                                  </div>
                                ))}
                              </div>
                            ) : (
                              <span className="mt-1.5 text-xs italic text-slate-400">Off</span>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>

          {live && (
            <div className="mt-4">
              <button
                onClick={saveBookingMode}
                disabled={savingMode}
                className="rounded-md bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-700 disabled:opacity-50"
              >
                {savingMode ? "Saving…" : "Save"}
              </button>
            </div>
          )}
        </CardContent>
      </Card>

      {/* Disconnect confirmation dialog */}
      {showDisconnectConfirm && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/30">
          <div className="mx-4 w-full max-w-md rounded-xl bg-white p-6 shadow-xl">
            <h3 className="text-base font-semibold text-slate-900">Disconnect Google Calendar?</h3>
            <div className="mt-3 space-y-2 text-sm text-slate-600">
              <p>
                Future bookings will no longer sync to Google Calendar and will be
                managed by Avansa only.
              </p>
              <p>
                Your existing Google Calendar events will remain in your calendar
                but won&apos;t be updated if bookings change.
              </p>
              <p>
                Upcoming bookings already synced to Google will continue to appear
                in Avansa — they just won&apos;t stay in sync.
              </p>
            </div>
            <div className="mt-5 flex justify-end gap-3">
              <button
                onClick={() => setShowDisconnectConfirm(false)}
                className="rounded-md border border-slate-200 px-4 py-2 text-sm font-medium text-slate-600 hover:bg-slate-50"
              >
                Cancel
              </button>
              <button
                onClick={disconnectGoogle}
                disabled={googleBusy}
                className="rounded-md bg-rose-600 px-4 py-2 text-sm font-medium text-white hover:bg-rose-700 disabled:opacity-50"
              >
                {googleBusy ? "Disconnecting…" : "Disconnect"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

// ── Profile tab ────────────────────────────────────────────────────────────

type HourSlot = { open: string; close: string } | null;
type HoursSchedule = Record<string, HourSlot>;

function defaultHoursSchedule(): HoursSchedule {
  const sched: HoursSchedule = {};
  for (const day of WEEKDAY_NAMES) sched[day] = null;
  for (const day of WEEKDAY_NAMES.slice(0, 5)) {
    sched[day] = { open: DEFAULT_OPEN_TIME, close: DEFAULT_CLOSE_TIME };
  }
  return sched;
}

function buildHoursSchedule(hours: Record<string, unknown>): HoursSchedule {
  if (Object.keys(hours).length === 0) return defaultHoursSchedule();

  const sched: HoursSchedule = {};
  for (const day of WEEKDAY_NAMES) sched[day] = null;
  for (const [day, times] of Object.entries(hours)) {
    if (typeof times === "object" && times !== null) {
      const t = times as { open?: string; close?: string };
      sched[day] = { open: t.open ?? DEFAULT_OPEN_TIME, close: t.close ?? DEFAULT_CLOSE_TIME };
    }
  }
  return sched;
}

function hoursScheduleToJson(sched: HoursSchedule): Record<string, { open: string; close: string }> {
  const result: Record<string, { open: string; close: string }> = {};
  for (const [day, slot] of Object.entries(sched)) {
    if (slot) result[day] = { open: slot.open, close: slot.close };
  }
  return result;
}

function ProfileTab({
  initialBusiness,
  voiceAgentEnabled,
  live,
  onBusinessChange,
}: {
  initialBusiness: Business | null;
  voiceAgentEnabled: boolean;
  live: boolean;
  onBusinessChange: (business: Business) => void;
}) {
  const sj = initialBusiness?.settings_json ?? {};
  const [name, setName] = useState(initialBusiness?.name ?? "");
  const [phone, setPhone] = useState(initialBusiness?.business_phone ?? "");
  const [timezone, setTimezone] = useState(initialBusiness?.timezone ?? DEFAULT_TIMEZONE);
  const [description, setDescription] = useState((sj.description as string) ?? "");
  const [address, setAddress] = useState((sj.address as string) ?? "");
  const [hours, setHours] = useState<HoursSchedule>(
    buildHoursSchedule((sj.hours as Record<string, unknown>) ?? {})
  );
  const [saving, setSaving] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [saved, setSaved] = useState(false);

  function toggleDay(day: string) {
    setHours((prev) => ({
      ...prev,
      [day]: prev[day] ? null : { open: DEFAULT_OPEN_TIME, close: DEFAULT_CLOSE_TIME },
    }));
  }

  function setHourTime(day: string, field: "open" | "close", value: string) {
    setHours((prev) => ({
      ...prev,
      [day]: { ...prev[day]!, [field]: value },
    }));
  }

  async function save() {
    setSaving(true);
    try {
      const updated = await api.updateBusiness({
        name,
        business_phone: phone,
        timezone,
        settings_json: {
          ...sj,
          description,
          address,
          hours: hoursScheduleToJson(hours),
        },
      });
      onBusinessChange(updated);
      if (voiceAgentEnabled) {
        setSyncing(true);
        await syncToVapi();
      }
      setSaved(true);
      setTimeout(() => setSaved(false), 3000);
    } finally {
      setSaving(false);
      setSyncing(false);
    }
  }

  return (
    <Card>
      <CardHeader>
        <h2 className="text-base font-semibold text-slate-900">Business Profile</h2>
      </CardHeader>
      <CardContent>
        <div className="flex max-w-lg flex-col gap-5">
          <label className="flex flex-col gap-1.5 text-sm">
            <span className="font-medium text-slate-600">Business name</span>
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              disabled={!live}
              className="rounded-md border border-slate-200 px-3 py-2 text-sm disabled:bg-slate-50 disabled:text-slate-400"
            />
          </label>

          <label className="flex flex-col gap-1.5 text-sm">
            <span className="font-medium text-slate-600">Description</span>
            <textarea
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              disabled={!live}
              rows={3}
              placeholder="Brief description of your business and what makes you unique…"
              className="rounded-md border border-slate-200 px-3 py-2 text-sm disabled:bg-slate-50 disabled:text-slate-400 resize-none"
            />
            <span className="text-xs text-slate-400">Included in your AI&apos;s knowledge about your business.</span>
          </label>

          <label className="flex flex-col gap-1.5 text-sm">
            <span className="font-medium text-slate-600">Address</span>
            <input
              value={address}
              onChange={(e) => setAddress(e.target.value)}
              disabled={!live}
              placeholder="123 Main St, Seattle, WA 98101"
              className="rounded-md border border-slate-200 px-3 py-2 text-sm disabled:bg-slate-50 disabled:text-slate-400"
            />
          </label>

          <label className="flex flex-col gap-1.5 text-sm">
            <span className="font-medium text-slate-600">Main phone</span>
            <input
              value={phone}
              onChange={(e) => setPhone(e.target.value)}
              disabled={!live}
              className="rounded-md border border-slate-200 px-3 py-2 text-sm disabled:bg-slate-50 disabled:text-slate-400"
            />
          </label>

          <label className="flex flex-col gap-1.5 text-sm">
            <span className="font-medium text-slate-600">
              Timezone (IMPORTANT: Please set your correct timezone)
            </span>
            <select
              value={timezone}
              onChange={(e) => setTimezone(e.target.value)}
              disabled={!live}
              className="rounded-md border border-slate-200 px-3 py-2 text-sm disabled:bg-slate-50 disabled:text-slate-400"
            >
              {TIMEZONE_OPTIONS.map((tz) => (
                <option key={tz} value={tz}>
                  {tz}
                </option>
              ))}
            </select>
          </label>

          <div className="flex flex-col gap-2 text-sm">
            <span className="font-medium text-slate-600">Business hours</span>
            <div className="space-y-2">
              {WEEKDAY_NAMES.map((day, idx) => {
                const slot = hours[day];
                return (
                  <div key={day} className="flex items-center gap-4">
                    <label className="flex w-28 items-center gap-2">
                      <input
                        type="checkbox"
                        checked={slot !== null}
                        onChange={() => live && toggleDay(day)}
                        disabled={!live}
                        className="rounded border-slate-300"
                      />
                      <span className={slot ? "font-medium text-slate-800" : "text-slate-400"}>
                        {WEEKDAY_LABELS[idx]}
                      </span>
                    </label>
                    {slot ? (
                      <div className="flex items-center gap-2">
                        <input
                          type="time"
                          value={slot.open}
                          onChange={(e) => setHourTime(day, "open", e.target.value)}
                          disabled={!live}
                          className="rounded border border-slate-200 px-2 py-1 text-sm disabled:bg-slate-50 disabled:text-slate-400"
                        />
                        <span className="text-slate-400">–</span>
                        <input
                          type="time"
                          value={slot.close}
                          onChange={(e) => setHourTime(day, "close", e.target.value)}
                          disabled={!live}
                          className="rounded border border-slate-200 px-2 py-1 text-sm disabled:bg-slate-50 disabled:text-slate-400"
                        />
                      </div>
                    ) : (
                      <span className="text-xs italic text-slate-400">Closed</span>
                    )}
                  </div>
                );
              })}
            </div>
          </div>

          {live && (
            <div className="flex items-center gap-3 pt-2">
              <button
                onClick={save}
                disabled={saving}
                className="rounded-md bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-700 disabled:opacity-50"
              >
                {saving ? (syncing ? "Syncing AI…" : "Saving…") : "Save changes"}
              </button>
              {saved && (
                <span className="text-xs text-emerald-600">
                  {voiceAgentEnabled ? "Saved & AI updated" : "Saved"}
                </span>
              )}
            </div>
          )}
        </div>
      </CardContent>
    </Card>
  );
}


// ── Knowledge tab ──────────────────────────────────────────────────────────

type AddMode = "url" | "text" | "pdf" | null;
type UrlStep = "form" | "discovering" | "select";

const CRAWL_MODE_OPTIONS = [
  { value: "exact", label: "Exact URL", description: "Index just this one page." },
  { value: "path", label: "All pages with this path", description: "Discover all pages that share this URL's path prefix." },
  { value: "domain", label: "All pages in this domain", description: "Discover all pages on the entire domain." },
];

function KnowledgeTab({ live }: { live: boolean }) {
  const [sources, setSources] = useState<KnowledgeSource[]>([]);
  const [loading, setLoading] = useState(true);
  const [addMode, setAddMode] = useState<AddMode>(null);
  // Text/PDF add state
  const [name, setName] = useState("");
  const [textValue, setTextValue] = useState("");
  const [pdfFile, setPdfFile] = useState<File | null>(null);
  const [saving, setSaving] = useState(false);
  // URL multi-step state
  const [urlStep, setUrlStep] = useState<UrlStep>("form");
  const [urlValue, setUrlValue] = useState("");
  const [crawlMode, setCrawlMode] = useState<"exact" | "path" | "domain">("exact");
  const [crawlLimit, setCrawlLimit] = useState(10);
  const [discovering, setDiscovering] = useState(false);
  const [discoveryError, setDiscoveryError] = useState("");
  const [discoveredUrls, setDiscoveredUrls] = useState<DiscoveredUrl[]>([]);
  const [selectedUrls, setSelectedUrls] = useState<Set<string>>(new Set());
  const [indexingBatch, setIndexingBatch] = useState(false);
  // Inline edit state
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [editName, setEditName] = useState("");
  const [editContent, setEditContent] = useState("");
  const [editUrl, setEditUrl] = useState("");
  const [editSaving, setEditSaving] = useState(false);

  // Poll the full list every 3s while any sources are pending/crawling
  useEffect(() => {
    let active = true;

    async function refresh() {
      const s = await api.listKnowledgeSources();
      if (!active) return;
      setSources(s);
      setLoading(false);
      if (s.some((src) => src.status === "pending" || src.status === "crawling")) {
        setTimeout(refresh, 3000);
      }
    }

    refresh();
    return () => { active = false; };
  }, []);

  function pollSource(id: string) {
    const poll = async () => {
      const updated = await api.getKnowledgeSource(id);
      setSources((prev) => prev.map((s) => (s.id === updated.id ? updated : s)));
      if (updated.status === "pending" || updated.status === "crawling") setTimeout(poll, 3000);
    };
    setTimeout(poll, 3000);
  }

  function resetForm() {
    setAddMode(null);
    setName("");
    setUrlValue("");
    setTextValue("");
    setPdfFile(null);
    setUrlStep("form");
    setCrawlMode("exact");
    setCrawlLimit(10);
    setDiscoveredUrls([]);
    setSelectedUrls(new Set());
    setDiscoveryError("");
  }

  async function discoverUrls() {
    if (!urlValue.trim()) return;
    setDiscovering(true);
    setDiscoveryError("");
    try {
      const found = await api.discoverKnowledgeUrls(urlValue.trim(), crawlMode, crawlLimit);
      setDiscoveredUrls(found);
      setSelectedUrls(new Set(found.map((u) => u.url)));
      setUrlStep("select");
    } catch (err) {
      setDiscoveryError(err instanceof Error ? err.message : "Discovery failed");
    } finally {
      setDiscovering(false);
    }
  }

  function toggleUrlSelection(url: string) {
    setSelectedUrls((prev) => {
      const next = new Set(prev);
      if (next.has(url)) next.delete(url);
      else next.add(url);
      return next;
    });
  }

  function toggleAllUrls() {
    if (selectedUrls.size === discoveredUrls.length) {
      setSelectedUrls(new Set());
    } else {
      setSelectedUrls(new Set(discoveredUrls.map((u) => u.url)));
    }
  }

  async function indexSelected() {
    const items = discoveredUrls
      .filter((u) => selectedUrls.has(u.url))
      .map((u) => ({ url: u.url, name: u.title || u.url }));
    if (items.length === 0) return;

    setIndexingBatch(true);
    try {
      const created = await api.crawlBatch(items);
      setSources((prev) => [...created, ...prev]);
      resetForm();
      created.forEach((s) => pollSource(s.id));
    } finally {
      setIndexingBatch(false);
    }
  }

  async function submitExactUrl() {
    const trimmedName = name.trim();
    const trimmedUrl = urlValue.trim();
    if (!trimmedName || !trimmedUrl) return;

    const form = new FormData();
    form.append("source_type", "url");
    form.append("name", trimmedName);
    form.append("source_uri", trimmedUrl);
    form.append("crawl_mode", "exact");

    setSaving(true);
    try {
      const created = await api.createKnowledgeSource(form);
      setSources((prev) => [created, ...prev]);
      resetForm();
      pollSource(created.id);
    } finally {
      setSaving(false);
    }
  }

  async function submitTextOrPdf() {
    const trimmedName = name.trim();
    if (!trimmedName) return;
    if (addMode === "text" && !textValue.trim()) return;
    if (addMode === "pdf" && !pdfFile) return;

    const form = new FormData();
    form.append("source_type", addMode!);
    form.append("name", trimmedName);
    if (addMode === "text") form.append("content", textValue.trim());
    if (addMode === "pdf" && pdfFile) form.append("file", pdfFile);

    setSaving(true);
    try {
      const created = await api.createKnowledgeSource(form);
      setSources((prev) => [created, ...prev]);
      resetForm();
      pollSource(created.id);
    } finally {
      setSaving(false);
    }
  }

  async function remove(id: string) {
    await api.deleteKnowledgeSource(id);
    setSources((prev) => prev.filter((s) => s.id !== id));
    if (expandedId === id) setExpandedId(null);
  }

  function expand(source: KnowledgeSource) {
    if (expandedId === source.id) {
      setExpandedId(null);
      return;
    }
    setExpandedId(source.id);
    setEditName(source.name);
    setEditContent(source.content ?? "");
    setEditUrl(source.source_uri ?? "");
  }

  async function saveEdit(source: KnowledgeSource, recrawl = false) {
    setEditSaving(true);
    try {
      const form = new FormData();
      if (editName !== source.name) form.append("name", editName);
      if (source.source_type === "text") form.append("content", editContent);
      if (source.source_type === "url" && recrawl) {
        // Re-crawl: send the URL so the API clears cached content and re-fetches
        form.append("source_uri", editUrl);
      } else if (source.source_type === "url" && !recrawl) {
        // Content edit: user edited the crawled text directly
        form.append("content", editContent);
      }
      const updated = await api.updateKnowledgeSource(source.id, form);
      setSources((prev) => prev.map((s) => (s.id === updated.id ? updated : s)));
      setExpandedId(null);
      if (updated.status === "pending") pollSource(updated.id);
    } finally {
      setEditSaving(false);
    }
  }

  function statusChip(source: KnowledgeSource) {
    if (source.status === "indexed")
      return <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 text-xs font-medium text-emerald-700">✓ indexed · {source.chunk_count} chunks</span>;
    if (source.status === "pending")
      return <span className="inline-flex items-center gap-1 rounded-full bg-amber-50 px-2 py-0.5 text-xs font-medium text-amber-700">⏳ indexing…</span>;
    if (source.status === "crawling")
      return <span className="inline-flex items-center gap-1 rounded-full bg-sky-50 px-2 py-0.5 text-xs font-medium text-sky-700">🕷 crawling…</span>;
    return <span className="inline-flex items-center gap-1 rounded-full bg-rose-50 px-2 py-0.5 text-xs font-medium text-rose-700">✗ failed</span>;
  }

  function typeBadge(t: KnowledgeSource["source_type"]) {
    const label = { url: "URL", text: "Text", pdf: "PDF" }[t];
    return <span className="rounded bg-slate-100 px-1.5 py-0.5 text-xs font-medium text-slate-500">{label}</span>;
  }

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader>
          <div className="flex items-center justify-between">
            <div>
              <h2 className="text-base font-semibold text-slate-900">Knowledge Base</h2>
              <p className="text-xs text-slate-500 mt-0.5">Documents and content your AI uses to answer questions. Service pricing is set in Services &amp; Pricing and always takes precedence.</p>
            </div>
            {live && !addMode && (
              <div className="flex gap-2">
                <button
                  onClick={() => setAddMode("url")}
                  className="rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                >
                  + Add URL
                </button>
                <button
                  onClick={() => setAddMode("text")}
                  className="rounded-md bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-700"
                >
                  + Add text
                </button>
                <button
                  onClick={() => setAddMode("pdf")}
                  className="rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                >
                  + Upload PDF
                </button>
              </div>
            )}
          </div>
        </CardHeader>

        {/* ── URL add form ─────────────────────────────────────────── */}
        {addMode === "url" && urlStep === "form" && (
          <div className="border-t border-slate-100 px-6 py-4 bg-slate-50">
            <div className="flex max-w-lg flex-col gap-4">
              <label className="flex flex-col gap-1 text-sm">
                <span className="font-medium text-slate-600">URL</span>
                <input
                  value={urlValue}
                  onChange={(e) => setUrlValue(e.target.value)}
                  placeholder="https://example.com/services"
                  className="rounded-md border border-slate-200 px-3 py-2 text-sm"
                  autoFocus
                />
              </label>

              <div className="flex flex-col gap-2 text-sm">
                <span className="font-medium text-slate-600">Crawl scope</span>
                <div className="space-y-2">
                  {CRAWL_MODE_OPTIONS.map((opt) => (
                    <label key={opt.value} className="flex cursor-pointer items-start gap-3 rounded-lg border border-slate-200 px-3 py-2.5 hover:bg-white has-[:checked]:border-slate-900 has-[:checked]:bg-white">
                      <input
                        type="radio"
                        name="crawl_mode"
                        value={opt.value}
                        checked={crawlMode === opt.value}
                        onChange={() => setCrawlMode(opt.value as "exact" | "path" | "domain")}
                        className="mt-0.5"
                      />
                      <div>
                        <p className="font-medium text-slate-800">{opt.label}</p>
                        <p className="text-xs text-slate-500">{opt.description}</p>
                      </div>
                    </label>
                  ))}
                </div>
              </div>

              {crawlMode !== "exact" && (
                <label className="flex items-center gap-3 text-sm">
                  <span className="font-medium text-slate-600">Page limit</span>
                  <input
                    type="number"
                    min={1}
                    max={50}
                    value={crawlLimit}
                    onChange={(e) => setCrawlLimit(Math.max(1, Math.min(50, parseInt(e.target.value) || 10)))}
                    className="w-20 rounded-md border border-slate-200 px-3 py-1.5 text-sm"
                  />
                  <span className="text-xs text-slate-400">max pages to discover (1–50)</span>
                </label>
              )}

              {discoveryError && <p className="text-xs text-rose-600">{discoveryError}</p>}

              <div className="flex gap-2 pt-1">
                {crawlMode === "exact" ? (
                  <>
                    <label className="flex flex-col gap-1 text-sm w-full">
                      <span className="font-medium text-slate-600">Name</span>
                      <input
                        value={name}
                        onChange={(e) => setName(e.target.value)}
                        placeholder="e.g. Services page"
                        className="rounded-md border border-slate-200 px-3 py-2 text-sm"
                      />
                    </label>
                  </>
                ) : null}
                {crawlMode === "exact" ? (
                  <div className="flex gap-2 pt-6 self-end">
                    <button
                      onClick={submitExactUrl}
                      disabled={saving || !urlValue.trim() || !name.trim()}
                      className="rounded-md bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-700 disabled:opacity-50 whitespace-nowrap"
                    >
                      {saving ? "Indexing…" : "Fetch & Index"}
                    </button>
                    <button
                      onClick={resetForm}
                      className="rounded-md border border-slate-200 px-4 py-2 text-sm text-slate-600 hover:bg-slate-100"
                    >
                      Cancel
                    </button>
                  </div>
                ) : (
                  <div className="flex gap-2">
                    <button
                      onClick={discoverUrls}
                      disabled={discovering || !urlValue.trim()}
                      className="rounded-md bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-700 disabled:opacity-50"
                    >
                      {discovering ? "Discovering…" : "Discover pages"}
                    </button>
                    <button
                      onClick={resetForm}
                      className="rounded-md border border-slate-200 px-4 py-2 text-sm text-slate-600 hover:bg-slate-100"
                    >
                      Cancel
                    </button>
                  </div>
                )}
              </div>
            </div>
          </div>
        )}

        {/* ── URL discovery results ─────────────────────────────────── */}
        {addMode === "url" && urlStep === "select" && (
          <div className="border-t border-slate-100 px-6 py-4 bg-slate-50">
            <div className="flex max-w-2xl flex-col gap-3">
              <div className="flex items-center justify-between">
                <p className="text-sm font-medium text-slate-700">
                  Found {discoveredUrls.length} page{discoveredUrls.length !== 1 ? "s" : ""}
                  <span className="ml-2 text-slate-400 font-normal">— select which to index</span>
                </p>
                <button onClick={toggleAllUrls} className="text-xs text-slate-500 hover:text-slate-800 underline">
                  {selectedUrls.size === discoveredUrls.length ? "Deselect all" : "Select all"}
                </button>
              </div>

              <div className="max-h-72 overflow-y-auto rounded-md border border-slate-200 bg-white divide-y divide-slate-100">
                {discoveredUrls.map((u) => (
                  <label key={u.url} className="flex cursor-pointer items-start gap-3 px-4 py-2.5 hover:bg-slate-50">
                    <input
                      type="checkbox"
                      checked={selectedUrls.has(u.url)}
                      onChange={() => toggleUrlSelection(u.url)}
                      className="mt-0.5 rounded border-slate-300"
                    />
                    <div className="min-w-0">
                      <p className="text-sm font-medium text-slate-800 truncate">{u.title || u.url}</p>
                      <p className="text-xs text-slate-400 truncate">{u.url}</p>
                    </div>
                  </label>
                ))}
              </div>

              <div className="flex gap-2 pt-1">
                <button
                  onClick={indexSelected}
                  disabled={indexingBatch || selectedUrls.size === 0}
                  className="rounded-md bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-700 disabled:opacity-50"
                >
                  {indexingBatch ? "Indexing…" : `Index ${selectedUrls.size} page${selectedUrls.size !== 1 ? "s" : ""}`}
                </button>
                <button
                  onClick={() => setUrlStep("form")}
                  className="rounded-md border border-slate-200 px-4 py-2 text-sm text-slate-600 hover:bg-slate-100"
                >
                  Back
                </button>
                <button
                  onClick={resetForm}
                  className="rounded-md border border-slate-200 px-4 py-2 text-sm text-slate-600 hover:bg-slate-100"
                >
                  Cancel
                </button>
              </div>
            </div>
          </div>
        )}

        {/* ── Text / PDF add form ───────────────────────────────────── */}
        {(addMode === "text" || addMode === "pdf") && (
          <div className="border-t border-slate-100 px-6 py-4 bg-slate-50">
            <div className="flex max-w-lg flex-col gap-3">
              <label className="flex flex-col gap-1 text-sm">
                <span className="font-medium text-slate-600">Name</span>
                <input
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="e.g. FAQ & Policies"
                  className="rounded-md border border-slate-200 px-3 py-2 text-sm"
                  autoFocus
                />
              </label>

              {addMode === "text" && (
                <label className="flex flex-col gap-1 text-sm">
                  <span className="font-medium text-slate-600">Content</span>
                  <textarea
                    value={textValue}
                    onChange={(e) => setTextValue(e.target.value)}
                    rows={6}
                    placeholder="Paste your FAQ, policies, or any content you want the AI to know…"
                    className="rounded-md border border-slate-200 px-3 py-2 text-sm resize-none"
                  />
                </label>
              )}
              {addMode === "pdf" && (
                <label className="flex flex-col gap-1 text-sm">
                  <span className="font-medium text-slate-600">PDF file</span>
                  <input
                    type="file"
                    accept=".pdf,application/pdf"
                    onChange={(e) => setPdfFile(e.target.files?.[0] ?? null)}
                    className="rounded-md border border-slate-200 px-3 py-2 text-sm text-slate-600 file:mr-3 file:rounded file:border-0 file:bg-slate-100 file:px-2 file:py-1 file:text-xs file:font-medium"
                  />
                  <span className="text-xs text-slate-400">Text is extracted on upload — the original file is not stored.</span>
                </label>
              )}

              <div className="flex gap-2 pt-1">
                <button
                  onClick={submitTextOrPdf}
                  disabled={saving || !name.trim()}
                  className="rounded-md bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-700 disabled:opacity-50"
                >
                  {saving ? "Indexing…" : addMode === "pdf" ? "Upload & Index" : "Save & Index"}
                </button>
                <button
                  onClick={resetForm}
                  className="rounded-md border border-slate-200 px-4 py-2 text-sm text-slate-600 hover:bg-slate-100"
                >
                  Cancel
                </button>
              </div>
            </div>
          </div>
        )}

        <CardContent className="p-0">
          {loading ? (
            <p className="px-6 py-8 text-sm text-slate-400">Loading…</p>
          ) : sources.length === 0 ? (
            <div className="px-6 py-10 text-center">
              <p className="text-sm text-slate-400">No knowledge sources yet.</p>
              <p className="text-xs text-slate-400 mt-1">Add a URL or paste text to train your AI.</p>
            </div>
          ) : (
            <table className="w-full text-sm">
              <thead className="bg-slate-50 text-left text-xs uppercase tracking-wide text-slate-500">
                <tr>
                  <th className="px-5 py-3 font-medium">Name</th>
                  <th className="px-5 py-3 font-medium">Type</th>
                  <th className="px-5 py-3 font-medium">Status</th>
                  <th className="px-5 py-3 font-medium"></th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {sources.map((source) => (
                  <Fragment key={source.id}>
                    <tr
                      className="hover:bg-slate-50 cursor-pointer"
                      onClick={() => expand(source)}
                    >
                      <td className="px-5 py-3 font-medium text-slate-800">
                        <span className="mr-1.5 text-slate-300">{expandedId === source.id ? "▾" : "▸"}</span>
                        {source.name}
                        {source.source_uri && (
                          <span className="ml-2 text-xs font-normal text-slate-400 truncate max-w-[200px] inline-block align-middle">{source.source_uri}</span>
                        )}
                      </td>
                      <td className="px-5 py-3">{typeBadge(source.source_type)}</td>
                      <td className="px-5 py-3">{statusChip(source)}</td>
                      <td className="px-5 py-3" onClick={(e) => e.stopPropagation()}>
                        {live && (
                          <button
                            onClick={() => remove(source.id)}
                            className="text-xs text-rose-400 hover:text-rose-700 underline underline-offset-2"
                          >
                            Delete
                          </button>
                        )}
                      </td>
                    </tr>
                    {expandedId === source.id && (
                      <tr className="bg-slate-50">
                        <td colSpan={4} className="px-6 py-4">
                          <div className="flex flex-col gap-3 max-w-2xl">
                            {/* Editable name for all types */}
                            <label className="flex flex-col gap-1 text-sm">
                              <span className="text-xs font-medium text-slate-500">Name</span>
                              <input
                                value={editName}
                                onChange={(e) => setEditName(e.target.value)}
                                className="rounded-md border border-slate-200 bg-white px-3 py-2 text-sm"
                              />
                            </label>

                            {source.source_type === "text" && (
                              <label className="flex flex-col gap-1 text-sm">
                                <span className="text-xs font-medium text-slate-500">Content</span>
                                <textarea
                                  value={editContent}
                                  onChange={(e) => setEditContent(e.target.value)}
                                  rows={8}
                                  className="rounded-md border border-slate-200 bg-white px-3 py-2 text-sm resize-y font-mono"
                                />
                              </label>
                            )}

                            {source.source_type === "url" && (
                              <>
                                <div className="flex flex-col gap-1 text-sm">
                                  <span className="text-xs font-medium text-slate-500">URL</span>
                                  <input
                                    value={editUrl}
                                    onChange={(e) => setEditUrl(e.target.value)}
                                    className="rounded-md border border-slate-200 bg-white px-3 py-2 text-sm"
                                  />
                                </div>
                                {source.content && (
                                  <label className="flex flex-col gap-1 text-sm">
                                    <span className="text-xs font-medium text-slate-500">Crawled content <span className="text-slate-400 font-normal">(editable)</span></span>
                                    <textarea
                                      value={editContent}
                                      onChange={(e) => setEditContent(e.target.value)}
                                      rows={10}
                                      className="rounded-md border border-slate-200 bg-white px-3 py-2 text-sm resize-y font-mono"
                                    />
                                  </label>
                                )}
                              </>
                            )}

                            {source.source_type === "pdf" && (
                              <>
                                <p className="text-xs text-slate-500">
                                  Original file: <span className="font-medium text-slate-700">{source.source_uri ?? "unknown"}</span>
                                </p>
                                {source.content && (
                                  <label className="flex flex-col gap-1 text-sm">
                                    <span className="text-xs font-medium text-slate-500">Extracted text <span className="text-slate-400 font-normal">(editable)</span></span>
                                    <textarea
                                      value={editContent}
                                      onChange={(e) => setEditContent(e.target.value)}
                                      rows={10}
                                      className="rounded-md border border-slate-200 bg-white px-3 py-2 text-sm resize-y font-mono"
                                    />
                                  </label>
                                )}
                              </>
                            )}

                            {live && (
                              <div className="flex gap-2">
                                {source.source_type === "url" ? (
                                  <>
                                    <button
                                      onClick={() => saveEdit(source, false)}
                                      disabled={editSaving}
                                      className="rounded-md bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-700 disabled:opacity-50"
                                    >
                                      {editSaving ? "Saving…" : "Save & Re-index"}
                                    </button>
                                    <button
                                      onClick={() => saveEdit(source, true)}
                                      disabled={editSaving || !editUrl.trim()}
                                      className="rounded-md border border-slate-200 px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-50"
                                    >
                                      {editSaving ? "…" : "Re-crawl URL"}
                                    </button>
                                  </>
                                ) : (
                                  <button
                                    onClick={() => saveEdit(source, false)}
                                    disabled={editSaving}
                                    className="rounded-md bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-700 disabled:opacity-50"
                                  >
                                    {editSaving ? "Saving…" : "Save & Re-index"}
                                  </button>
                                )}
                                <button
                                  onClick={() => setExpandedId(null)}
                                  className="rounded-md border border-slate-200 px-4 py-2 text-sm text-slate-600 hover:bg-slate-100"
                                >
                                  Cancel
                                </button>
                              </div>
                            )}
                          </div>
                        </td>
                      </tr>
                    )}
                  </Fragment>
                ))}
              </tbody>
            </table>
          )}
        </CardContent>
      </Card>
    </div>
  );
}

// ── Voice Agent tab ────────────────────────────────────────────────────────

const TONE_OPTIONS = [
  { value: "friendly_concise", label: "Friendly & Efficient", description: "Warm but gets to the point. Best for most businesses." },
  { value: "professional", label: "Professional", description: "Precise and respectful. Minimal small talk." },
  { value: "warm", label: "Warm & Personal", description: "Empathetic and conversational. Great for high-touch services." },
];

// Takes an explicit business timezone (`tz`). The Voice Agent tab is a Client
// Component, so without `timeZone` toLocaleString would fall back to the
// browser's tz — wrong for an owner viewing the dashboard from a different
// region than their business. Falls back to the browser tz if tz is null
// (defensive against the parent failing to load the business).
function formatDeployedAt(iso: string, tz: string | null): string {
  if (!iso) return "Never synced";
  try {
    return new Date(iso).toLocaleString(undefined, {
      month: "short", day: "numeric", year: "numeric",
      hour: "numeric", minute: "2-digit",
      timeZone: tz ?? undefined,
    });
  } catch {
    return iso;
  }
}

function VoiceAgentTab({
  initialBusiness,
  initialAgent,
  voiceAgentEnabled,
  onAgentEnabledChange,
  onAgentChange,
  onBusinessChange,
  live,
}: {
  initialBusiness: Business | null;
  initialAgent: Agent | null;
  voiceAgentEnabled: boolean;
  onAgentEnabledChange: (v: boolean) => void;
  onAgentChange: (agent: Agent) => void;
  onBusinessChange: (business: Business | ((prev: Business | null) => Business | null)) => void;
  live: boolean;
}) {
  const sj = initialBusiness?.settings_json ?? {};
  const [tone, setTone] = useState(initialAgent?.tone ?? "friendly_concise");
  const [instructions, setInstructions] = useState(initialAgent?.instructions ?? "");
  const [intakeInstructions, setIntakeInstructions] = useState(initialAgent?.intake_instructions ?? "");
  const [useKnowledge, setUseKnowledge] = useState(initialAgent?.use_knowledge ?? true);
  const [firstMessage, setFirstMessage] = useState(initialAgent?.opening_message ?? "");
  const [phoneNumber, setPhoneNumber] = useState((sj.vapi_phone_number as string) ?? "");
  const [deployedAt, setDeployedAt] = useState((sj.vapi_deployed_at as string) ?? "");
  const [saving, setSaving] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [saved, setSaved] = useState(false);
  const [togglingEnabled, setTogglingEnabled] = useState(false);
  const [confirmPhone, setConfirmPhone] = useState(false);
  const [provisioningPhone, setProvisioningPhone] = useState(false);
  const [phoneError, setPhoneError] = useState("");
  const [areaCode, setAreaCode] = useState("");

  async function handleToggle(newEnabled: boolean) {
    if (!initialAgent) return;
    setTogglingEnabled(true);
    try {
      const updated = await api.updateAgent(initialAgent.id, { voice_agent_enabled: newEnabled });
      onAgentChange(updated);
      onAgentEnabledChange(newEnabled);
      setSyncing(true);
      const deployed = await syncToVapi();
      setDeployedAt(deployed);
    } finally {
      setTogglingEnabled(false);
      setSyncing(false);
    }
  }

  async function save() {
    if (!initialAgent) return;
    setSaving(true);
    try {
      const updatedAgent = await api.updateAgent(initialAgent.id, {
        tone,
        instructions: instructions.trim() || null,
        intake_instructions: intakeInstructions.trim() || null,
        opening_message: firstMessage.trim() || null,
        use_knowledge: useKnowledge,
      });
      onAgentChange(updatedAgent);
      if (voiceAgentEnabled) {
        setSyncing(true);
        const deployed = await syncToVapi();
        setDeployedAt(deployed);
      }
      setSaved(true);
      setTimeout(() => setSaved(false), 3000);
    } finally {
      setSaving(false);
      setSyncing(false);
    }
  }

  async function getPhoneNumber() {
    setProvisioningPhone(true);
    setPhoneError("");
    try {
      const result = await api.provisionPhone(areaCode.trim() || undefined);
      setPhoneNumber(result.phone_number);
      onBusinessChange((prev) =>
        prev
          ? {
              ...prev,
              settings_json: {
                ...prev.settings_json,
                vapi_phone_number: result.phone_number,
              },
            }
          : prev
      );
      setConfirmPhone(false);
    } catch (err) {
      setPhoneError(err instanceof Error ? err.message : "Failed to provision number");
    } finally {
      setProvisioningPhone(false);
    }
  }

  return (
    <div className="space-y-4">
      {/* Voice Calls section — voice-only */}
      <Card>
        <CardHeader>
          <h2 className="text-base font-semibold text-slate-900">Voice Calls</h2>
          <p className="text-xs text-slate-500">Voice calls only.</p>
        </CardHeader>
        <CardContent>
          <div className="flex flex-col gap-5">
            {/* Enable/disable toggle */}
            <div className="flex items-center justify-between rounded-lg border border-slate-200 px-4 py-3">
              <div>
                <p className="text-sm font-medium text-slate-800">Voice Agent</p>
                <p className="text-xs text-slate-500">
                  {voiceAgentEnabled ? "Active — answering calls" : "Inactive - not answering calls "}
                </p>
              </div>
              <button
                onClick={() => live && handleToggle(!voiceAgentEnabled)}
                disabled={!live || togglingEnabled}
                className={`relative inline-flex h-6 w-11 flex-shrink-0 cursor-pointer rounded-full border-2 border-transparent transition-colors duration-200 focus:outline-none disabled:opacity-50 ${
                  voiceAgentEnabled ? "bg-emerald-500" : "bg-slate-200"
                }`}
              >
                <span
                  className={`inline-block h-5 w-5 transform rounded-full bg-white shadow transition duration-200 ${
                    voiceAgentEnabled ? "translate-x-5" : "translate-x-0"
                  }`}
                />
              </button>
            </div>
            {syncing && !saving && (
              <p className="text-xs text-slate-500">Syncing to voice assistant…</p>
            )}

            {/* Phone number */}
            <div className="flex flex-col gap-2 text-sm">
              <span className="font-medium text-slate-600">AI Phone Number</span>

              {/* Display existing number if provisioned */}
              {phoneNumber && (
                <>
                  <div className="flex items-center gap-3">
                    <span className="rounded-md border border-slate-200 bg-slate-50 px-3 py-2 font-mono text-slate-800">
                      {formatPhone(phoneNumber)}
                    </span>
                    <span className="text-xs text-slate-400">Share this number with customers or forward your main line to it.</span>
                  </div>
                  {/* No self-serve release: giving the number up can't be undone, and a
                      business that leaves usually wants it ported to them instead. */}
                  <p className="text-xs text-slate-500">
                    To stop phone calls, turn off Voice Agent above. To give up this number or move it to another
                    provider, contact{" "}
                    <a href="mailto:support@avansa.ai" className="underline hover:text-slate-700">
                      support@avansa.ai
                    </a>
                    .
                  </p>
                </>
              )}

              {confirmPhone && !phoneNumber ? (
                <div className="flex flex-col gap-3 rounded-md border border-amber-200 bg-amber-50 px-4 py-3">
                  <p className="text-xs text-amber-800">
                    This will provision a dedicated phone number for your AI receptionist. Calls to this number will be answered by your AI.
                  </p>
                  <label className="flex flex-col gap-1 text-xs">
                    <span className="font-medium text-slate-700">Preferred area code <span className="font-normal text-slate-400">(optional)</span></span>
                    <input
                      value={areaCode}
                      onChange={(e) => setAreaCode(e.target.value.replace(/\D/g, "").slice(0, 3))}
                      placeholder="e.g. 206"
                      maxLength={3}
                      className="w-24 rounded border border-slate-300 px-2 py-1.5 text-sm"
                    />
                    <span className="text-slate-400">We&apos;ll try to match this area code; availability varies by region.</span>
                  </label>
                  {phoneError && <p className="text-xs text-rose-600">{phoneError}</p>}
                  <div className="flex gap-2">
                    <button
                      onClick={getPhoneNumber}
                      disabled={provisioningPhone}
                      className="rounded bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-700 disabled:opacity-50"
                    >
                      {provisioningPhone ? "Provisioning…" : "Confirm"}
                    </button>
                    <button
                      onClick={() => { setConfirmPhone(false); setPhoneError(""); setAreaCode(""); }}
                      className="rounded border border-slate-200 px-3 py-1.5 text-xs text-slate-600 hover:bg-slate-100"
                    >
                      Cancel
                    </button>
                  </div>
                </div>
              ) : !phoneNumber ? (
                <div className="flex flex-col gap-1">
                  <button
                    onClick={() => setConfirmPhone(true)}
                    disabled={!live}
                    className="w-fit rounded-md border border-slate-300 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40"
                  >
                    Get Your AI Phone Number
                  </button>
                  <span className="text-xs text-slate-400">
                    A dedicated number answered by your AI receptionist.
                  </span>
                </div>
              ) : null}
            </div>

            {/* Last synced */}
            {deployedAt && (
              <p className="text-xs text-slate-400">
                Last synced: {formatDeployedAt(deployedAt, initialBusiness?.timezone ?? null)}
              </p>
            )}
          </div>
        </CardContent>
      </Card>

      {/* AI Personality section — shared between voice and chat */}
      <Card>
        <CardHeader>
          <h2 className="text-base font-semibold text-slate-900">AI Concierge Settings</h2>
          <p className="text-xs text-slate-500">These settings apply to both your voice and chat assistant.</p>
        </CardHeader>
        <CardContent>
          <div className="flex max-w-lg flex-col gap-5">
            {/* Tone */}
            <div className="flex flex-col gap-2 text-sm">
              <span className="font-medium text-slate-600">Tone</span>
              <div className="space-y-2">
                {TONE_OPTIONS.map((opt) => (
                  <label key={opt.value} className="flex cursor-pointer items-start gap-3 rounded-lg border border-slate-200 px-4 py-3 hover:bg-slate-50 has-[:checked]:border-slate-900 has-[:checked]:bg-slate-50">
                    <input
                      type="radio"
                      name="tone"
                      value={opt.value}
                      checked={tone === opt.value}
                      onChange={() => live && setTone(opt.value)}
                      disabled={!live}
                      className="mt-0.5"
                    />
                    <div>
                      <p className="font-medium text-slate-800">{opt.label}</p>
                      <p className="text-xs text-slate-500">{opt.description}</p>
                    </div>
                  </label>
                ))}
              </div>
            </div>

            {/* First message */}
            <label className="flex flex-col gap-1.5 text-sm">
              <span className="font-medium text-slate-600">Greeting message</span>
              <textarea
                value={firstMessage}
                onChange={(e) => setFirstMessage(e.target.value)}
                disabled={!live}
                rows={2}
                placeholder={`Hi, you've reached ${initialBusiness?.name ?? "us"}. How can I help you today?`}
                className="rounded-md border border-slate-200 px-3 py-2 text-sm disabled:bg-slate-50 disabled:text-slate-400 resize-none"
              />
              <span className="text-xs text-slate-400">What your AI says when it picks up.</span>
            </label>

            {/* Intake questions */}
            <label className="flex flex-col gap-1.5 text-sm">
              <span className="font-medium text-slate-600">Intake questions</span>
              <textarea
                value={intakeInstructions}
                onChange={(e) => setIntakeInstructions(e.target.value)}
                disabled={!live}
                rows={10}
                placeholder={`Leave blank for the default. Or list the questions you want the AI to ask, one per line, e.g.:\n1. What service do you need?\n2. How urgent is the service request?\n3. What is your name and best callback number\n4. Other information that you want to provide?`}
                className="rounded-md border border-slate-200 px-3 py-2 text-sm disabled:bg-slate-50 disabled:text-slate-400 resize-none font-mono"
              />
              <span className="text-xs text-slate-400">Replaces the default intake list in the AI&apos;s system prompt. Customize per your vertical.</span>
            </label>

            {/* Custom instructions */}
            <label className="flex flex-col gap-1.5 text-sm">
              <span className="font-medium text-slate-600">Custom instructions</span>
              <textarea
                value={instructions}
                onChange={(e) => setInstructions(e.target.value)}
                disabled={!live}
                rows={4}
                placeholder="e.g. Always ask if the customer has a home warranty before quoting. Never quote over the phone without a site visit."
                className="rounded-md border border-slate-200 px-3 py-2 text-sm disabled:bg-slate-50 disabled:text-slate-400 resize-none"
              />
              <span className="text-xs text-slate-400">Additional guidance added verbatim at the end of the AI&apos;s instructions.</span>
            </label>

            {/* Knowledge base toggle */}
            <div className="flex items-center justify-between rounded-lg border border-slate-200 px-4 py-3">
              <div>
                <p className="text-sm font-medium text-slate-800">Search knowledge base</p>
                <p className="text-xs text-slate-500">
                  Your AI will look up FAQs, policies, and custom content when answering questions.
                </p>
              </div>
              <button
                onClick={() => live && setUseKnowledge(!useKnowledge)}
                disabled={!live}
                className={`relative inline-flex h-6 w-11 flex-shrink-0 cursor-pointer rounded-full border-2 border-transparent transition-colors duration-200 focus:outline-none disabled:opacity-50 ${
                  useKnowledge ? "bg-emerald-500" : "bg-slate-200"
                }`}
              >
                <span
                  className={`inline-block h-5 w-5 transform rounded-full bg-white shadow transition duration-200 ${
                    useKnowledge ? "translate-x-5" : "translate-x-0"
                  }`}
                />
              </button>
            </div>

            {live && (
              <div className="flex items-center gap-3 pt-2">
                <button
                  onClick={save}
                  disabled={saving || !initialAgent}
                  className="rounded-md bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-700 disabled:opacity-50"
                >
                  {saving ? (syncing ? "Syncing AI…" : "Saving…") : "Save changes"}
                </button>
                {saved && (
                  <span className="text-xs text-emerald-600">
                    {voiceAgentEnabled ? "Saved & both chat and voice AI agents are updated" : "Saved"}
                  </span>
                )}
              </div>
            )}
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
