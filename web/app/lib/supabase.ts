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
  return createBrowserClient(SUPABASE_URL, SUPABASE_ANON_KEY);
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
      set(name: string, value: string, options: CookieOptions) {
        cookieStore.set?.(name, value, options);
      },
      remove(name: string, options: CookieOptions) {
        cookieStore.set?.(name, "", { ...options, maxAge: 0 });
      },
    },
  });
}
