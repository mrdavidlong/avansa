/**
 * Supabase PKCE auth callback handler.
 *
 * Password-reset and invite emails use PKCE flow: Supabase's /auth/v1/verify
 * endpoint verifies the one-time token and redirects here with ?code=...  The
 * code must be exchanged for a session using the same code verifier that was
 * generated when the reset was requested.
 *
 * Why server-side: @supabase/ssr stores the PKCE code verifier in a cookie
 * (not localStorage), so exchangeCodeForSession must run in a server context
 * (Route Handler or Server Action) where cookies are readable and writable.
 * Client-side exchange fails with "PKCE code verifier not found in storage"
 * if the user opens the link in a different tab or after clearing storage.
 *
 * After a successful exchange the session lives in cookies and the set-password
 * page picks it up via supabaseBrowser() without needing URL tokens.
 */

import { NextResponse } from "next/server";
import { cookies } from "next/headers";
import { createServerClient } from "@supabase/ssr";

const SUPABASE_URL = process.env.NEXT_PUBLIC_SUPABASE_URL ?? "";
const SUPABASE_ANON_KEY = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY ?? "";

export async function GET(request: Request) {
  const url = new URL(request.url);
  const code = url.searchParams.get("code");
  const errorParam = url.searchParams.get("error");
  const errorDescription = url.searchParams.get("error_description") ?? "";

  // Supabase sends error params here when the OTP is already expired or used.
  if (errorParam) {
    const dest = new URL("/auth/set-password", url.origin);
    dest.searchParams.set("error", errorParam);
    dest.searchParams.set("error_description", errorDescription);
    return NextResponse.redirect(dest);
  }

  if (!code) {
    const dest = new URL("/auth/set-password", url.origin);
    dest.searchParams.set("error", "missing_code");
    dest.searchParams.set(
      "error_description",
      "No authorization code in the link. Please request a new password reset.",
    );
    return NextResponse.redirect(dest);
  }

  const cookieStore = cookies();
  const supabase = createServerClient(SUPABASE_URL, SUPABASE_ANON_KEY, {
    cookies: {
      get(name) {
        return cookieStore.get(name)?.value;
      },
      set(name, value, options) {
        try {
          cookieStore.set({ name, value, ...options });
        } catch {
          // Route Handlers should be writable; swallow just in case.
        }
      },
      remove(name, options) {
        try {
          cookieStore.set({ name, value: "", ...options, maxAge: 0 });
        } catch {}
      },
    },
  });

  const { error: exchangeError } =
    await supabase.auth.exchangeCodeForSession(code);

  if (exchangeError) {
    const dest = new URL("/auth/set-password", url.origin);
    dest.searchParams.set("error", "exchange_failed");
    dest.searchParams.set("error_description", exchangeError.message);
    return NextResponse.redirect(dest);
  }

  // Session is now in cookies. Redirect to set-password; the page will read
  // the session via supabaseBrowser() and let the user set their password.
  return NextResponse.redirect(new URL("/auth/set-password", url.origin));
}
