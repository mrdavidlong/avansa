"use client";

import { useState } from "react";
import { Tabs, TabsList, TabsTrigger, TabsContent } from "@/components/ui/tabs";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import {
  api,
  type Business,
  type ServiceCatalogItem,
  type Provider,
  type AvailabilitySlotInput,
} from "@/lib/api";

const WEEKDAY_LABELS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

// ── Root ───────────────────────────────────────────────────────────────────

interface Props {
  initialBusiness: Business | null;
  initialServices: ServiceCatalogItem[];
  initialProviders: Provider[];
  live: boolean;
}

export function SettingsTabs({
  initialBusiness,
  initialServices,
  initialProviders,
  live,
}: Props) {
  return (
    <Tabs defaultValue="services">
      <TabsList>
        <TabsTrigger value="services">Services &amp; Pricing</TabsTrigger>
        <TabsTrigger value="availability">Availability</TabsTrigger>
        <TabsTrigger value="profile">Business Profile</TabsTrigger>
      </TabsList>
      <TabsContent value="services">
        <ServicesTab initialServices={initialServices} live={live} />
      </TabsContent>
      <TabsContent value="availability">
        <AvailabilityTab initialProviders={initialProviders} live={live} />
      </TabsContent>
      <TabsContent value="profile">
        <ProfileTab initialBusiness={initialBusiness} live={live} />
      </TabsContent>
    </Tabs>
  );
}

// ── Services tab ───────────────────────────────────────────────────────────

function ServicesTab({
  initialServices,
  live,
}: {
  initialServices: ServiceCatalogItem[];
  live: boolean;
}) {
  const [services, setServices] = useState<ServiceCatalogItem[]>(initialServices);
  const [saving, setSaving] = useState<string | null>(null);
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

  async function saveEdit(id: string) {
    setSaving(id);
    try {
      const updated = await api.updateService(id, {
        name: editName,
        duration_min: editDuration,
        price_range_min: editMin ? parseFloat(editMin) : null,
        price_range_max: editMax ? parseFloat(editMax) : null,
      });
      setServices((prev) => prev.map((s) => (s.id === id ? updated : s)));
      setEditId(null);
    } finally {
      setSaving(null);
    }
  }

  async function deleteService(id: string) {
    setSaving(id);
    try {
      await api.deleteService(id);
      setServices((prev) => prev.filter((s) => s.id !== id));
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
      setServices((prev) => [...prev, created]);
      setNewName("");
      setNewDuration(60);
      setNewMin("");
      setNewMax("");
      setShowAdd(false);
    } finally {
      setSaving(null);
    }
  }

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center justify-between">
          <h2 className="text-base font-semibold text-slate-900">Services &amp; Pricing</h2>
          {live && (
            <button
              onClick={() => setShowAdd(true)}
              className="rounded-md bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-700"
            >
              + Add service
            </button>
          )}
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
}: {
  initialProviders: Provider[];
  live: boolean;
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
      await api.replaceProviderAvailability(providerId, slots);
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

function ProfileTab({
  initialBusiness,
  live,
}: {
  initialBusiness: Business | null;
  live: boolean;
}) {
  const [name, setName] = useState(initialBusiness?.name ?? "");
  const [phone, setPhone] = useState(initialBusiness?.business_phone ?? "");
  const [timezone, setTimezone] = useState(initialBusiness?.timezone ?? "");
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);

  async function save() {
    setSaving(true);
    try {
      await api.updateBusiness({ name, business_phone: phone, timezone });
      setSaved(true);
      setTimeout(() => setSaved(false), 2000);
    } finally {
      setSaving(false);
    }
  }

  return (
    <Card>
      <CardHeader>
        <h2 className="text-base font-semibold text-slate-900">Business Profile</h2>
      </CardHeader>
      <CardContent>
        <div className="flex max-w-md flex-col gap-4">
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
            <span className="font-medium text-slate-600">Main phone</span>
            <input
              value={phone}
              onChange={(e) => setPhone(e.target.value)}
              disabled={!live}
              className="rounded-md border border-slate-200 px-3 py-2 text-sm disabled:bg-slate-50 disabled:text-slate-400"
            />
          </label>
          <label className="flex flex-col gap-1.5 text-sm">
            <span className="font-medium text-slate-600">Timezone</span>
            <input
              value={timezone}
              onChange={(e) => setTimezone(e.target.value)}
              disabled={!live}
              className="rounded-md border border-slate-200 px-3 py-2 text-sm disabled:bg-slate-50 disabled:text-slate-400"
            />
          </label>
          {live && (
            <div className="flex items-center gap-3 pt-2">
              <button
                onClick={save}
                disabled={saving}
                className="rounded-md bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-700 disabled:opacity-50"
              >
                {saving ? "Saving…" : "Save changes"}
              </button>
              {saved && <span className="text-xs text-emerald-600">Saved</span>}
            </div>
          )}
        </div>
      </CardContent>
    </Card>
  );
}
