"use client";

import { useEffect, useState, type FormEvent } from "react";
import {
  supabaseBrowser,
  isSupabaseConfigured,
  signOutClient,
} from "@/lib/supabase";

/**
 * Set-password page — the landing spot for Supabase invite and password-reset
 * links.
 *
 * Why a Client Component: invite links use Supabase's *implicit* flow, where
 * the session arrives in the URL **hash** (`#access_token=…&type=invite`). The
 * hash never reaches the server, so a Route Handler can't see it — the session
 * has to be picked up in the browser.
 *
 * Why we adopt the session explicitly (setSession) instead of relying on the
 * client's auto `detectSessionInUrl`: if a *different* user (e.g. a platform
 * admin) is already signed in on this browser, we must deterministically switch
 * to the **invited** account named in the link — otherwise `updateUser` would
 * change the wrong person's password and the dashboard would keep showing the
 * old user. We read the link's tokens, `setSession({...})` to make that the
 * active account, show whose account it is, and after the password is set we
 * **sign out and bounce to /login** so the dashboard session is exactly the
 * account they just activated (no admin carryover).
 */

type Status = "loading" | "ready" | "invalid";

export default function SetPasswordPage() {
  const [status, setStatus] = useState<Status>("loading");
  const [accountEmail, setAccountEmail] = useState<string>("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    if (!isSupabaseConfigured()) {
      setStatus("invalid");
      setError(
        "Supabase is not configured. Set NEXT_PUBLIC_SUPABASE_URL and NEXT_PUBLIC_SUPABASE_ANON_KEY.",
      );
      return;
    }

    // Read link material *synchronously*, before constructing the client, so an
    // auto-detect pass can't strip the hash out from under us.
    const hashParams = new URLSearchParams(
      window.location.hash.replace(/^#/, ""),
    );
    const query = new URL(window.location.href).searchParams;

    // Supabase signals an expired / already-used link via error params (e.g.
    // `error_code=otp_expired`), in the hash or the query string.
    const linkError =
      hashParams.get("error_description") || query.get("error_description");
    if (linkError) {
      setStatus("invalid");
      setError(linkError.replace(/\+/g, " "));
      return;
    }

    const accessToken = hashParams.get("access_token");
    const refreshToken = hashParams.get("refresh_token");
    const code = query.get("code");

    const supabase = supabaseBrowser();

    async function init() {
      let email: string | undefined;

      if (accessToken && refreshToken) {
        // Implicit flow (admin invites + password resets): adopt the invited
        // account from the link, replacing any other session on this browser.
        const { data, error: sessionError } = await supabase.auth.setSession({
          access_token: accessToken,
          refresh_token: refreshToken,
        });
        if (sessionError) {
          setStatus("invalid");
          setError(sessionError.message);
          return;
        }
        email = data.session?.user.email ?? undefined;
      } else if (code) {
        // PKCE flow: shouldn't reach here — the /auth/callback route handler
        // exchanges the code server-side and redirects here without ?code=.
        // Handle it as a fallback in case of a direct deep-link.
        const { data, error: exchangeError } =
          await supabase.auth.exchangeCodeForSession(code);
        if (exchangeError) {
          setStatus("invalid");
          setError(
            "This reset link has already been used or expired. Please request a new one.",
          );
          return;
        }
        email = data.session?.user.email ?? undefined;
      } else {
        // No URL tokens — check for a session established server-side by
        // /auth/callback (PKCE exchange stores the session in cookies).
        const { data: sessionData } = await supabase.auth.getSession();
        if (sessionData.session?.user.email) {
          email = sessionData.session.user.email;
        } else {
          setStatus("invalid");
          setError("Open the password link from your email to continue.");
          return;
        }
      }

      if (!email) {
        setStatus("invalid");
        setError("Couldn't read your account from this link.");
        return;
      }
      setAccountEmail(email);
      setStatus("ready");
    }

    void init();
  }, []);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);

    if (password.length < 8) {
      setError("Password must be at least 8 characters.");
      return;
    }
    if (password !== confirm) {
      setError("Passwords don't match.");
      return;
    }

    setSubmitting(true);
    try {
      const supabase = supabaseBrowser();
      const { error: updateError } = await supabase.auth.updateUser({
        password,
      });
      if (updateError) {
        setError(updateError.message);
        return;
      }
      // Sign out the invite/recovery session and clear the acting-business
      // cookie, then send them to /login to sign in cleanly as themselves.
      // This guarantees the dashboard session is the account they just
      // activated — not a platform-admin session that may have been open in
      // this same browser.
      await signOutClient();
      window.location.href = `/login?activated=1&email=${encodeURIComponent(accountEmail)}`;
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-navy-950 px-4 py-12">
      <div className="w-full max-w-md">
        <div className="mb-8 text-center">
          <h1 className="text-3xl font-bold tracking-tight text-white">
            Avansa
          </h1>
          <p className="mt-2 text-sm text-slate-400">
            AI front office for service businesses
          </p>
        </div>

        <div className="rounded-xl bg-white p-8 shadow-2xl">
          {status === "loading" && (
            <p className="text-sm text-slate-500">Verifying your link…</p>
          )}

          {status === "invalid" && (
            <>
              <h2 className="mb-1 text-xl font-semibold text-slate-900">
                Link expired or invalid
              </h2>
              <p className="mb-6 text-sm text-slate-500">
                {error ??
                  "This invitation or reset link is no longer valid. Ask for a new one."}
              </p>
              <a
                href="/login"
                className="inline-block rounded-md bg-brand px-4 py-2.5 text-sm font-semibold text-white shadow-sm transition-colors hover:bg-brand-dark"
              >
                Back to sign in
              </a>
            </>
          )}

          {status === "ready" && (
            <>
              <h2 className="mb-1 text-xl font-semibold text-slate-900">
                Create your password
              </h2>
              <p className="mb-4 text-sm text-slate-500">
                Set a password to finish activating your account.
              </p>
              <p className="mb-6 rounded-md bg-slate-50 px-3 py-2 text-xs text-slate-600">
                Setting the password for{" "}
                <span className="font-semibold text-slate-900">
                  {accountEmail}
                </span>
              </p>

              <form onSubmit={handleSubmit} className="space-y-4">
                <div>
                  <label
                    htmlFor="password"
                    className="block text-xs font-medium text-slate-700"
                  >
                    New password
                  </label>
                  <input
                    id="password"
                    type="password"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    required
                    autoComplete="new-password"
                    className="mt-1 block w-full rounded-md border border-slate-300 px-3 py-2 text-sm shadow-sm focus:border-brand focus:outline-none focus:ring-1 focus:ring-brand"
                  />
                </div>

                <div>
                  <label
                    htmlFor="confirm"
                    className="block text-xs font-medium text-slate-700"
                  >
                    Confirm password
                  </label>
                  <input
                    id="confirm"
                    type="password"
                    value={confirm}
                    onChange={(e) => setConfirm(e.target.value)}
                    required
                    autoComplete="new-password"
                    className="mt-1 block w-full rounded-md border border-slate-300 px-3 py-2 text-sm shadow-sm focus:border-brand focus:outline-none focus:ring-1 focus:ring-brand"
                  />
                </div>

                {error && (
                  <p className="rounded-md bg-red-50 px-3 py-2 text-xs text-red-700">
                    {error}
                  </p>
                )}

                <button
                  type="submit"
                  disabled={submitting}
                  className="w-full rounded-md bg-brand px-4 py-2.5 text-sm font-semibold text-white shadow-sm transition-colors hover:bg-brand-dark disabled:cursor-not-allowed disabled:opacity-60"
                >
                  {submitting ? "Saving…" : "Set password"}
                </button>
              </form>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
