"use client";

import { useEffect, useState } from "react";
import { api, type Business } from "@/lib/api";

function getCookie(name: string): string {
  if (typeof document === "undefined") return "";
  const match = document.cookie.match(new RegExp(`(?:^|; )${name}=([^;]*)`));
  return match ? decodeURIComponent(match[1]) : "";
}

function setCookie(name: string, value: string) {
  document.cookie = `${name}=${encodeURIComponent(value)}; path=/; max-age=86400`;
}

export function BusinessSwitcher() {
  const [businesses, setBusinesses] = useState<Business[]>([]);
  const [current, setCurrent] = useState<string>("");

  useEffect(() => {
    setCurrent(getCookie("avansa_acting_biz"));
    api.listAdminBusinesses().then(setBusinesses).catch(() => {});
  }, []);

  function handleSwitch(bizId: string) {
    setCookie("avansa_acting_biz", bizId);
    window.location.reload();
  }

  if (businesses.length === 0) {
    return (
      <div className="text-xs font-medium text-slate-200">Loading…</div>
    );
  }

  const activeName =
    businesses.find((b) => b.id === current)?.name ?? businesses[0]?.name;

  if (businesses.length === 1) {
    return <div className="text-xs font-medium text-slate-200">{activeName}</div>;
  }

  return (
    <div className="space-y-1">
      <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">
        Active business
      </div>
      <select
        value={current || businesses[0]?.id}
        onChange={(e) => handleSwitch(e.target.value)}
        className="w-full rounded-md border border-navy-700 bg-navy-900 px-2 py-1.5 text-xs font-medium text-slate-200 focus:outline-none focus:ring-1 focus:ring-brand"
      >
        {businesses.map((b) => (
          <option key={b.id} value={b.id}>
            {b.name}
          </option>
        ))}
      </select>
    </div>
  );
}
