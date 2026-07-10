/**
 * Supabase client factories.
 *
 * Use `supabaseBrowser()` in client components ("use client").
 * Use `supabaseServer()` in Server Components, Route Handlers, and Middleware
 * — it reads/writes the auth cookie from the Next.js cookies store.
 *
 * Auth env vars (see .env.example):
 *   NEXT_PUBLIC_SUPABASE_URL
 *   NEXT_PUBLIC_SUPABASE_ANON_KEY
 *
 * If the env vars are unset (e.g. local dev before David hooks up Supabase),
 * the factories still return a client — Supabase JS just won't have a valid
 * session, so all auth checks fall back to "unauthenticated". The backend's
 * dev-mode fallback (api/app/core/auth.py) keeps the dashboard usable in that
 * state.
 */

import {
  createBrowserClient,
  createServerClient,
  type CookieOptions,
} from "@supabase/ssr";

const SUPABASE_URL = process.env.NEXT_PUBLIC_SUPABASE_URL ?? "";
const SUPABASE_ANON_KEY = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY ?? "";

export function isSupabaseConfigured(): boolean {
  return Boolean(SUPABASE_URL && SUPABASE_ANON_KEY);
}

export function supabaseBrowser() {
  // Implicit flow: tokens arrive in the URL hash fragment, no PKCE code
  // verifier needed. PKCE (the @supabase/ssr default) stores the verifier in
  // localStorage, which breaks when the reset link is opened in a different
  // browser, WebView, or tab — producing "PKCE code verifier not found".
  return createBrowserClient(SUPABASE_URL, SUPABASE_ANON_KEY, {
    auth: { flowType: "implicit" },
  });
}

/** Cookie the business switcher uses to pick the acting tenant. */
export const ACTING_BUSINESS_COOKIE = "avansa_acting_biz";

/**
 * Clear the acting-business cookie (client-side). Call on sign-out / login so a
 * stale `X-Avansa-Acting-Business-Id` can't 403 a subsequent non-admin session.
 */
export function clearActingBusinessCookie(): void {
  document.cookie = `${ACTING_BUSINESS_COOKIE}=; path=/; max-age=0`;
}

/**
 * Sign out of Supabase (if configured) and clear the acting-business cookie.
 * Navigation is left to the caller so each site can pick its own destination.
 */
export async function signOutClient(): Promise<void> {
  if (isSupabaseConfigured()) {
    await supabaseBrowser().auth.signOut();
  }
  clearActingBusinessCookie();
}

// Cookie helpers for server-side clients. `cookieStore` is the object returned
// by `cookies()` from `next/headers`, passed in by the caller so this file
// doesn't pull in next/headers itself (which would break middleware imports).
export function supabaseServerFromCookies(cookieStore: {
  get: (name: string) => { value: string } | undefined;
  set?: (name: string, value: string, options: CookieOptions) => void;
}) {
  return createServerClient(SUPABASE_URL, SUPABASE_ANON_KEY, {
    cookies: {
      get(name: string) {
        return cookieStore.get(name)?.value;
      },
      // `set`/`remove` are invoked when @supabase/ssr refreshes an expiring
      // JWT. In a Server Component the cookie store is read-only and the
      // call throws `Cookies can only be modified in a Server Action or
      // Route Handler` — which, unhandled, kills the dev server and the
      // request. Swallow that specific failure so the refreshed session is
      // still usable in-memory for this request; the client-side Supabase
      // SDK will persist the refresh on the next browser-side call.
      // (Supabase's own Next 14 docs recommend this exact pattern when
      // there's no middleware to refresh cookies in a writable context.)
      set(name: string, value: string, options: CookieOptions) {
        try {
          cookieStore.set?.(name, value, options);
        } catch {
          // read-only context (Server Component) — fine to ignore
        }
      },
      remove(name: string, options: CookieOptions) {
        try {
          cookieStore.set?.(name, "", { ...options, maxAge: 0 });
        } catch {
          // read-only context (Server Component) — fine to ignore
        }
      },
    },
  });
}
