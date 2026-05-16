"use client";

import { useState } from "react";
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
  type ServiceCatalogItem,
  type Provider,
  type AvailabilitySlotInput,
} from "@/lib/api";
import { IntegrationsTab } from "./integrations-tab";

const WEEKDAY_LABELS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const WEEKDAY_NAMES = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"];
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

async function syncToVapi(): Promise<string> {
  const result = await api.deployToVapi();
  return result.deployed_at;
}

// ── Root ───────────────────────────────────────────────────────────────────

interface Props {
  initialBusiness: Business | null;
  initialServices: ServiceCatalogItem[];
  initialProviders: Provider[];
  initialAgent: Agent | null;
  live: boolean;
}

const VALID_TABS = ["services", "availability", "profile", "concierge", "integrations"];

export function SettingsTabs({
  initialBusiness,
  initialServices,
  initialProviders,
  initialAgent,
  live,
}: Props) {
  const searchParams = useSearchParams();
  const tabParam = searchParams.get("tab") ?? "";
  const defaultTab = VALID_TABS.includes(tabParam) ? tabParam : "services";

  const [business, setBusiness] = useState<Business | null>(initialBusiness);
  const [services, setServices] = useState<ServiceCatalogItem[]>(initialServices);
  const [providers, setProviders] = useState<Provider[]>(initialProviders);
  const [agent, setAgent] = useState<Agent | null>(initialAgent);
  const [voiceAgentEnabled, setVoiceAgentEnabled] = useState(initialAgent?.voice_agent_enabled ?? false);

  return (
    <Tabs defaultValue={defaultTab}>
      <TabsList>
        <TabsTrigger value="services">Services &amp; Pricing</TabsTrigger>
        <TabsTrigger value="availability">Availability</TabsTrigger>
        <TabsTrigger value="profile">Business Profile</TabsTrigger>
        <TabsTrigger value="concierge">Concierge Agent</TabsTrigger>
        <TabsTrigger value="integrations">Integrations</TabsTrigger>
      </TabsList>
      <TabsContent value="services">
        <ServicesTab
          initialServices={services}
          voiceAgentEnabled={voiceAgentEnabled}
          live={live}
          onServicesChange={setServices}
        />
      </TabsContent>
      <TabsContent value="availability">
        <AvailabilityTab
          initialProviders={providers}
          live={live}
          onProvidersChange={setProviders}
        />
      </TabsContent>
      <TabsContent value="profile">
        <ProfileTab
          initialBusiness={business}
          voiceAgentEnabled={voiceAgentEnabled}
          live={live}
          onBusinessChange={setBusiness}
        />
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
      <TabsContent value="integrations">
        <IntegrationsTab live={live} />
      </TabsContent>
    </Tabs>
  );
}

// ── Services tab ───────────────────────────────────────────────────────────

function ServicesTab({
  initialServices,
  voiceAgentEnabled,
  live,
  onServicesChange,
}: {
  initialServices: ServiceCatalogItem[];
  voiceAgentEnabled: boolean;
  live: boolean;
  onServicesChange: (services: ServiceCatalogItem[]) => void;
}) {
  const [services, setServices] = useState<ServiceCatalogItem[]>(initialServices);
  const [saving, setSaving] = useState<string | null>(null);
  const [synced, setSynced] = useState(false);
  const [editId, setEditId] = useState<string | null>(null);
  const [editName, setEditName] = useState("");
  const [editDuration, setEditDuration] = useState(60);
  const [editMin, setEditMin] = useState("");
  const [editMax, setEditMax] = useState("");
  const [showAdd, setShowAdd] = useState(false);
  const [newName, setNewName] = useState("");
  const [newDuration, setNewDuration] = useState(60);
  const [newMin, setNewMin] = useState("");
  const [newMax, setNewMax] = useState("");

  function startEdit(svc: ServiceCatalogItem) {
    setEditId(svc.id);
    setEditName(svc.name);
    setEditDuration(svc.duration_min);
    setEditMin(svc.price_range_min?.toString() ?? "");
    setEditMax(svc.price_range_max?.toString() ?? "");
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
      </CardHeader>
      <CardContent className="p-0">
        <table className="w-full text-sm">
          <thead className="bg-slate-50 text-left text-xs uppercase tracking-wide text-slate-500">
            <tr>
              <th className="px-5 py-3 font-medium">Name</th>
              <th className="px-5 py-3 font-medium">Duration</th>
              <th className="px-5 py-3 font-medium">Price range</th>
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
                  </td>
                  <td className="px-5 py-3">
                    {live && (
                      <div className="flex gap-3">
                        <button
                          onClick={() => startEdit(svc)}
                          className="text-xs text-slate-400 hover:text-slate-700 hover:underline"
                        >
                          Edit
                        </button>
                        <button
                          onClick={() => deleteService(svc.id)}
                          disabled={saving === svc.id}
                          className="text-xs text-rose-400 hover:text-rose-700 hover:underline disabled:opacity-50"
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

type DaySlot = { start: string; end: string } | null;
type Schedule = Record<number, DaySlot>;

function buildSchedule(provider: Provider): Schedule {
  const sched: Schedule = {};
  for (let d = 0; d < 7; d++) sched[d] = null;
  for (const slot of provider.availability) {
    sched[slot.weekday] = {
      start: slot.start_time.slice(0, 5),
      end: slot.end_time.slice(0, 5),
    };
  }
  return sched;
}

function AvailabilityTab({
  initialProviders,
  live,
  onProvidersChange,
}: {
  initialProviders: Provider[];
  live: boolean;
  onProvidersChange: (providers: Provider[]) => void;
}) {
  const [schedules, setSchedules] = useState<Record<string, Schedule>>(
    Object.fromEntries(initialProviders.map((p) => [p.id, buildSchedule(p)]))
  );
  const [saving, setSaving] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);

  async function saveProvider(providerId: string) {
    setSaving(providerId);
    const sched = schedules[providerId];
    const slots: AvailabilitySlotInput[] = [];
    for (let d = 0; d < 7; d++) {
      const slot = sched[d];
      if (slot) slots.push({ weekday: d, start_time: slot.start, end_time: slot.end });
    }
    try {
      const availability = await api.replaceProviderAvailability(providerId, slots);
      onProvidersChange(
        initialProviders.map((provider) =>
          provider.id === providerId ? { ...provider, availability } : provider
        )
      );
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
        [day]: prev[providerId][day] ? null : { start: "08:00", end: "17:00" },
      },
    }));
  }

  function setTime(
    providerId: string,
    day: number,
    field: "start" | "end",
    value: string
  ) {
    setSchedules((prev) => ({
      ...prev,
      [providerId]: {
        ...prev[providerId],
        [day]: { ...prev[providerId][day]!, [field]: value },
      },
    }));
  }

  return (
    <div className="space-y-6">
      {initialProviders.map((provider) => (
        <Card key={provider.id}>
          <CardHeader>
            <div className="flex items-center justify-between">
              <h2 className="text-base font-semibold text-slate-900">{provider.name}</h2>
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
                    {saving === provider.id ? "Saving…" : "Save schedule"}
                  </button>
                </div>
              )}
            </div>
          </CardHeader>
          <CardContent>
            <div className="space-y-2">
              {WEEKDAY_LABELS.map((label, dayIndex) => {
                const slot = schedules[provider.id]?.[dayIndex] ?? null;
                return (
                  <div key={dayIndex} className="flex items-center gap-4 text-sm">
                    <label className="flex w-28 items-center gap-2">
                      <input
                        type="checkbox"
                        checked={slot !== null}
                        onChange={() => live && toggle(provider.id, dayIndex)}
                        disabled={!live}
                        className="rounded border-slate-300"
                      />
                      <span className={slot ? "font-medium text-slate-800" : "text-slate-400"}>
                        {label}
                      </span>
                    </label>
                    {slot ? (
                      <div className="flex items-center gap-2">
                        <input
                          type="time"
                          value={slot.start}
                          onChange={(e) =>
                            setTime(provider.id, dayIndex, "start", e.target.value)
                          }
                          disabled={!live}
                          className="rounded border border-slate-200 px-2 py-1 text-sm disabled:bg-slate-50 disabled:text-slate-400"
                        />
                        <span className="text-slate-400">–</span>
                        <input
                          type="time"
                          value={slot.end}
                          onChange={(e) =>
                            setTime(provider.id, dayIndex, "end", e.target.value)
                          }
                          disabled={!live}
                          className="rounded border border-slate-200 px-2 py-1 text-sm disabled:bg-slate-50 disabled:text-slate-400"
                        />
                      </div>
                    ) : (
                      <span className="text-xs italic text-slate-400">Off</span>
                    )}
                  </div>
                );
              })}
            </div>
          </CardContent>
        </Card>
      ))}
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

// ── Voice Agent tab ────────────────────────────────────────────────────────

const TONE_OPTIONS = [
  { value: "friendly_concise", label: "Friendly & Efficient", description: "Warm but gets to the point. Best for most businesses." },
  { value: "professional", label: "Professional", description: "Precise and respectful. Minimal small talk." },
  { value: "warm", label: "Warm & Personal", description: "Empathetic and conversational. Great for high-touch services." },
];

function formatDeployedAt(iso: string): string {
  if (!iso) return "Never synced";
  try {
    return new Date(iso).toLocaleString(undefined, {
      month: "short", day: "numeric", year: "numeric",
      hour: "numeric", minute: "2-digit",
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
                <div className="flex items-center gap-3">
                  <span className="rounded-md border border-slate-200 bg-slate-50 px-3 py-2 font-mono text-slate-800">
                    {formatPhone(phoneNumber)}
                  </span>
                  <span className="text-xs text-slate-400">Share this number with customers or forward your main line to it.</span>
                </div>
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
                Last synced: {formatDeployedAt(deployedAt)}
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
              <span className="text-xs text-slate-400">Specific guidance added verbatim to your AI&apos;s instructions.</span>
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
