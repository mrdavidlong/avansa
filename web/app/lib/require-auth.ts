/**
 * Auth-gate helpers for App Router server components.
 *
 * Why these live in a layout/page helper instead of middleware:
 * Next.js 14.2 middleware runs in the Edge runtime (V8 isolates) and the
 * dashboard's Edge bundle was crashing on every request with
 * `ReferenceError: __dirname is not defined` — even after we stripped
 * @supabase/ssr out of the middleware source. The Edge bundle still picked
 * up `__dirname` somewhere (likely a Next.js 14.2.15-emitted polyfill).
 *
 * Pages and layouts run in the Node.js runtime where `__dirname` exists,
 * so moving the auth gate here sidesteps the Edge issue entirely. We
 * accept the slightly later check (page-render time vs. edge) — the
 * tradeoff is fine because:
 *
 *   1. The real security boundary is in lib/server-api.ts, which validates
 *      the Supabase JWT on every backend call via supabaseServerFromCookies.
 *      A forged session cookie gets past the redirect but bounces at the
 *      data layer. Middleware would be belt-and-suspenders; the layer
 *      that matters is intact.
 *
 *   2. The Sidebar + layout shell don't render any data before requireAuth()
 *      runs, so unauthed users see a brief blank flash then redirect — no
 *      data leak.
 *
 * Cookie matching: Supabase sets `sb-<project-ref>-auth-token`. We pattern-
 * match on `sb-*-auth-token` so the ref isn't hard-coded (survives ref
 * changes / migrations).
 */

import { cookies } from "next/headers";
import { redirect } from "next/navigation";

function hasSessionCookie(): boolean {
  const cookieStore = cookies();
  return cookieStore
    .getAll()
    .some((c) => c.name.startsWith("sb-") && c.name.endsWith("-auth-token"));
}

/** Call at the top of a protected page. Redirects to /login if not signed in. */
export function requireAuth(): void {
  if (!hasSessionCookie()) {
    redirect("/login");
  }
}

/** Call at the top of /login. Redirects to /overview if already signed in. */
export function redirectIfAuthed(): void {
  if (hasSessionCookie()) {
    redirect("/overview");
  }
}
