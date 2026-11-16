"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  LayoutDashboard,
  Inbox,
  Users,
  BookUser,
  Calendar,
  CalendarDays,
  Bell,
  Settings as SettingsIcon,
  ShieldCheck,
  LogOut,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { api } from "@/lib/api";
import { BusinessSwitcher } from "./business-switcher";
import { signOutClient } from "@/lib/supabase";
import { isBareRoute } from "@/lib/routes";

const navItems = [
  { href: "/overview", label: "Overview", icon: LayoutDashboard },
  { href: "/inbox", label: "Inbox", icon: Inbox },
  { href: "/leads", label: "Leads", icon: Users },
  { href: "/contacts", label: "Contacts", icon: BookUser },
  { href: "/bookings", label: "Bookings", icon: Calendar },
  { href: "/calendar", label: "Calendar", icon: CalendarDays },
  { href: "/followups", label: "Follow-ups", icon: Bell },
  { href: "/settings", label: "Settings", icon: SettingsIcon },
] as const;

export function Sidebar() {
  const pathname = usePathname();
  const router = useRouter();
  const [isAdmin, setIsAdmin] = useState(false);
  const [userEmail, setUserEmail] = useState<string>("");

  // Best-effort: ask the API who the caller is so we can surface the Admin nav
  // (platform_admin) and show the signed-in email. Silently no-ops on failure
  // (e.g. when the dev fallback isn't admin or the request is unauthenticated).
  useEffect(() => {
    if (isBareRoute(pathname)) return;
    api
      .getMe()
      .then((me) => {
        setIsAdmin(Boolean(me?.platform_admin));
        setUserEmail(me?.email ?? "");
      })
      .catch(() => {});
  }, [pathname]);

  if (isBareRoute(pathname)) return null;

  async function handleSignOut() {
    await signOutClient();
    // Full reload so middleware re-evaluates and clears any cached state.
    window.location.href = "/login";
  }

  return (
    <aside className="sticky top-0 hidden h-screen w-60 shrink-0 border-r border-slate-200 bg-navy-950 text-slate-100 md:flex md:flex-col">
      {/* Brand */}
      <div className="flex h-16 items-center px-6">
        <Link
          href="/overview"
          className="text-2xl font-bold tracking-tight text-white"
        >
          Avansa
        </Link>
      </div>

      {/* Nav */}
      <nav className="flex-1 space-y-1 overflow-y-auto px-3 py-4">
        {navItems.map(({ href, label, icon: Icon }) => {
          const active = pathname === href || pathname.startsWith(`${href}/`);
          return (
            <Link
              key={href}
              href={href}
              className={cn(
                "flex items-center gap-3 rounded-md px-3 py-2 text-sm font-medium transition-colors",
                active
                  ? "bg-brand text-white"
                  : "text-slate-300 hover:bg-navy-800 hover:text-white",
              )}
            >
              <Icon className="h-4 w-4" />
              {label}
            </Link>
          );
        })}
        {isAdmin && (
          <Link
            href="/admin"
            className={cn(
              "mt-4 flex items-center gap-3 rounded-md px-3 py-2 text-sm font-medium transition-colors",
              pathname.startsWith("/admin")
                ? "bg-brand text-white"
                : "text-slate-300 hover:bg-navy-800 hover:text-white",
            )}
          >
            <ShieldCheck className="h-4 w-4" />
            Admin
          </Link>
        )}
      </nav>

      {/* Footer — business switcher + signed-in user + sign out */}
      <div className="space-y-2 border-t border-navy-800 p-4">
        <BusinessSwitcher />
        {userEmail && (
          <div
            className="truncate px-3 text-[11px] text-slate-400"
            title={userEmail}
          >
            Signed in as <span className="text-slate-200">{userEmail}</span>
          </div>
        )}
        <button
          type="button"
          onClick={handleSignOut}
          className="flex w-full items-center gap-2 rounded-md px-3 py-2 text-xs font-medium text-slate-400 transition-colors hover:bg-navy-800 hover:text-white"
        >
          <LogOut className="h-3.5 w-3.5" />
          Sign out
        </button>
      </div>
    </aside>
  );
}
