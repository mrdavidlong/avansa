"use client";

import { usePathname } from "next/navigation";

export function ShellMain({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const isBareRoute =
    pathname?.startsWith("/widget") || pathname?.startsWith("/login");

  if (isBareRoute) {
    return <>{children}</>;
  }

  return (
    <main className="flex-1 overflow-x-auto bg-slate-50">
      <div className="mx-auto max-w-7xl px-6 py-8 md:px-10 md:py-10">
        {children}
      </div>
    </main>
  );
}
