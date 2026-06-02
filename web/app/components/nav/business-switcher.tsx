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
  // null = unknown (still loading), false = not admin (show plain name),
  // true = admin (render the switcher).
  const [isAdmin, setIsAdmin] = useState<boolean | null>(null);
  const [businesses, setBusinesses] = useState<Business[]>([]);
  const [ownBusinessName, setOwnBusinessName] = useState<string>("");
  const [current, setCurrent] = useState<string>("");

  useEffect(() => {
    api
      .getMe()
      .then((me) => {
        setIsAdmin(me.platform_admin);
        // Source of truth: what the API is actually filtering on right now.
        // If the cookie was missing or stale, this re-syncs both so the
        // dropdown selection always matches the data being loaded.
        setCurrent(me.acting_business_id);
        if (me.platform_admin) {
          // Only platform admins are allowed to send
          // X-Avansa-Acting-Business-Id — the backend 403s that header for
          // anyone else (api/app/core/auth.py:266). For regular owners the
          // cookie is not just unnecessary (their user.business_id already
          // scopes every query) — it's actively harmful, so make sure we
          // never set it AND defensively clear any stale value left over
          // from a prior admin session.
          if (getCookie("avansa_acting_biz") !== me.acting_business_id) {
            setCookie("avansa_acting_biz", me.acting_business_id);
          }
          return api.listAdminBusinesses().then(setBusinesses);
        }
        if (getCookie("avansa_acting_biz")) {
          document.cookie = "avansa_acting_biz=; path=/; max-age=0";
        }
        return api
          .getBusiness()
          .then((b) => setOwnBusinessName(b.name))
          .catch(() => undefined);
      })
      .catch(() => setIsAdmin(false));
  }, []);

  // Non-admin (regular owner/staff): show the business name as plain text.
  if (isAdmin === false) {
    if (!ownBusinessName) return null;
    return (
      <div className="truncate text-xs font-medium text-slate-200" title={ownBusinessName}>
        {ownBusinessName}
      </div>
    );
  }

  // Admin path still resolving, or business list still loading.
  if (isAdmin === null || businesses.length === 0) {
    return <div className="text-xs font-medium text-slate-200">Loading…</div>;
  }

  const activeName = businesses.find((b) => b.id === current)?.name;

  if (businesses.length === 1) {
    return <div className="text-xs font-medium text-slate-200">{activeName}</div>;
  }

  function handleSwitch(bizId: string) {
    setCookie("avansa_acting_biz", bizId);
    window.location.reload();
  }

  return (
    <div className="space-y-1">
      <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">
        Active business
      </div>
      <select
        value={current}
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
