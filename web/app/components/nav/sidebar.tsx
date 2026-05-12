"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  LayoutDashboard,
  Inbox,
  Users,
  Calendar,
  Bell,
  Settings as SettingsIcon,
} from "lucide-react";
import { cn } from "@/lib/utils";

const navItems = [
  { href: "/overview", label: "Overview", icon: LayoutDashboard },
  { href: "/inbox", label: "Inbox", icon: Inbox },
  { href: "/leads", label: "Leads", icon: Users },
  { href: "/bookings", label: "Bookings", icon: Calendar },
  { href: "/followups", label: "Follow-ups", icon: Bell },
  { href: "/settings", label: "Settings", icon: SettingsIcon },
] as const;

export function Sidebar() {
  const pathname = usePathname();

  if (pathname.startsWith("/widget")) return null;

  return (
    <aside className="hidden w-60 shrink-0 border-r border-slate-200 bg-navy-950 text-slate-100 md:flex md:flex-col">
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
      <nav className="flex-1 space-y-1 px-3 py-4">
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
      </nav>

      {/* Footer */}
      <div className="border-t border-navy-800 p-4 text-xs text-slate-400">
        <div className="font-medium text-slate-200">Mike&apos;s HVAC</div>
        <div>Bellevue, WA</div>
      </div>
    </aside>
  );
}
