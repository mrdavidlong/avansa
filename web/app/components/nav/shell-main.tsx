"use client";

import { usePathname } from "next/navigation";
import { isBareRoute } from "@/lib/routes";

export function ShellMain({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();

  if (isBareRoute(pathname)) {
    return <div className="flex-1">{children}</div>;
  }

  return (
    <main className="flex-1 overflow-x-auto bg-slate-50">
      <div className="mx-auto max-w-7xl px-6 py-8 md:px-10 md:py-10">
        {children}
      </div>
    </main>
  );
}
