"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { ACTING_BUSINESS_COOKIE } from "@/lib/supabase";

function getCookie(name: string): string {
  if (typeof document === "undefined") return "";
  const match = document.cookie.match(new RegExp(`(?:^|; )${name}=([^;]*)`));
  return match ? decodeURIComponent(match[1]) : "";
}

function setCookie(name: string, value: string) {
  document.cookie = `${name}=${encodeURIComponent(value)}; path=/; max-age=86400`;
}

type Option = { id: string; name: string };

export function BusinessSwitcher() {
  // null = still loading. Once loaded, `options` are the businesses this user
  // can act as — every tenant for a platform admin, or their own memberships
  // otherwise — and `current` is the one the API is scoped to right now.
  const [options, setOptions] = useState<Option[] | null>(null);
  const [current, setCurrent] = useState<string>("");

  useEffect(() => {
    api
      .getMe()
      .then(async (me) => {
        // Source of truth: what the API is actually filtering on right now, so
        // the dropdown selection always matches the data being loaded even if
        // the acting-business cookie was missing or stale.
        setCurrent(me.acting_business_id);

        if (me.platform_admin) {
          // Admins may act as any tenant; keep the cookie in sync with the
          // business the API resolved us to.
          if (getCookie(ACTING_BUSINESS_COOKIE) !== me.acting_business_id) {
            setCookie(ACTING_BUSINESS_COOKIE, me.acting_business_id);
          }
          const businesses = await api.listAdminBusinesses();
          setOptions(businesses.map((b) => ({ id: b.id, name: b.name })));
          return;
        }

        // Regular users switch only among the businesses they're a member of.
        // The backend ignores the acting header for any other target, so a
        // single-membership user never needs the cookie — clear a stale one.
        if (me.memberships.length <= 1 && getCookie(ACTING_BUSINESS_COOKIE)) {
          document.cookie = `${ACTING_BUSINESS_COOKIE}=; path=/; max-age=0`;
        }
        setOptions(
          me.memberships.map((m) => ({ id: m.business_id, name: m.business_name })),
        );
      })
      .catch(() => setOptions([]));
  }, []);

  if (options === null) {
    return <div className="text-xs font-medium text-slate-200">Loading…</div>;
  }

  const activeName = options.find((o) => o.id === current)?.name ?? "";

  // Nothing to switch between → show the active business name as plain text.
  if (options.length <= 1) {
    if (!activeName) return null;
    return (
      <div className="truncate text-xs font-medium text-slate-200" title={activeName}>
        {activeName}
      </div>
    );
  }

  function handleSwitch(bizId: string) {
    setCookie(ACTING_BUSINESS_COOKIE, bizId);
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
        {options.map((o) => (
          <option key={o.id} value={o.id}>
            {o.name}
          </option>
        ))}
      </select>
    </div>
  );
}
