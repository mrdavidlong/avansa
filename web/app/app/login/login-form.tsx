"use client";

import { useEffect, useState, type FormEvent } from "react";
import { supabaseBrowser, isSupabaseConfigured } from "@/lib/supabase";

function friendlyResetError(raw: string): string {
  const lower = raw.toLowerCase();
  if (lower.includes("rate limit") || lower.includes("email rate limit")) {
    return "Too many reset attempts. Please wait an hour before trying again.";
  }
  return raw;
}

export default function LoginForm() {
  const [mode, setMode] = useState<"signin" | "forgot">("signin");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  // After a successful set-password (invite acceptance / reset), the
  // set-password page signs out and redirects here with ?activated=1&email=…
  // so the user signs in cleanly as themselves. Prefill the email and confirm.
  // (Read from window rather than useSearchParams to avoid a Suspense boundary.)
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (params.get("activated")) {
      const activatedEmail = params.get("email") ?? "";
      if (activatedEmail) setEmail(activatedEmail);
      setNotice("Password set. Sign in to continue.");
      return;
    }

    // In PKCE flow, Supabase can redirect auth errors (e.g. otp_expired from a
    // password-reset link) to the site URL instead of the redirectTo URL. The
    // site URL root bounces unauthenticated users through / → /overview → here,
    // preserving the hash. Forward those errors to /auth/set-password where the
    // proper error UI lives, rather than silently showing the sign-in form.
    const hashParams = new URLSearchParams(
      window.location.hash.replace(/^#/, ""),
    );
    if (hashParams.get("error") || params.get("error")) {
      window.location.replace(
        `/auth/set-password${window.location.search}${window.location.hash}`,
      );
    }
  }, []);

  function switchMode(next: "signin" | "forgot") {
    setMode(next);
    setError(null);
    setNotice(null);
  }

  async function handleForgotPassword(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setNotice(null);
    if (!isSupabaseConfigured()) {
      setError(
        "Supabase is not configured. Set NEXT_PUBLIC_SUPABASE_URL and NEXT_PUBLIC_SUPABASE_ANON_KEY.",
      );
      return;
    }
    setSubmitting(true);
    try {
      const supabase = supabaseBrowser();
      const { error: resetError } = await supabase.auth.resetPasswordForEmail(
        email,
        { redirectTo: `${window.location.origin}/auth/set-password` },
      );
      if (resetError) {
        setError(friendlyResetError(resetError.message));
        return;
      }
      setNotice(
        "If an account exists for that email, a password-reset link is on its way.",
      );
    } finally {
      setSubmitting(false);
    }
  }

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setNotice(null);
    setSubmitting(true);
    try {
      if (!isSupabaseConfigured()) {
        setError(
          "Supabase is not configured. Set NEXT_PUBLIC_SUPABASE_URL and NEXT_PUBLIC_SUPABASE_ANON_KEY.",
        );
        return;
      }
      const supabase = supabaseBrowser();
      const { error: signInError } = await supabase.auth.signInWithPassword({
        email,
        password,
      });
      if (signInError) {
        setError(signInError.message);
        return;
      }
      // A leftover acting-business cookie from a prior admin session is inert
      // for a non-admin (the API ignores X-Avansa-Acting-Business-Id unless the
      // caller is a platform admin) and the BusinessSwitcher reconciles it on
      // load, so no manual clear is needed here.
      // Full reload so middleware re-evaluates with the new session cookie.
      window.location.href = "/overview";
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
          {mode === "signin" ? (
            <>
              <h2 className="mb-1 text-xl font-semibold text-slate-900">
                Sign in
              </h2>
              <p className="mb-6 text-sm text-slate-500">
                Access your dashboard
              </p>

              <form onSubmit={handleSubmit} className="space-y-4">
                <div>
                  <label
                    htmlFor="email"
                    className="block text-xs font-medium text-slate-700"
                  >
                    Email
                  </label>
                  <input
                    id="email"
                    type="email"
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    required
                    autoComplete="email"
                    className="mt-1 block w-full rounded-md border border-slate-300 px-3 py-2 text-sm shadow-sm focus:border-brand focus:outline-none focus:ring-1 focus:ring-brand"
                  />
                </div>

                <div>
                  <label
                    htmlFor="password"
                    className="block text-xs font-medium text-slate-700"
                  >
                    Password
                  </label>
                  <input
                    id="password"
                    type="password"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    required
                    autoComplete="current-password"
                    className="mt-1 block w-full rounded-md border border-slate-300 px-3 py-2 text-sm shadow-sm focus:border-brand focus:outline-none focus:ring-1 focus:ring-brand"
                  />
                </div>

                {error && (
                  <p className="rounded-md bg-red-50 px-3 py-2 text-xs text-red-700">
                    {error}
                  </p>
                )}

                {notice && (
                  <p className="rounded-md bg-emerald-50 px-3 py-2 text-xs text-emerald-700">
                    {notice}
                  </p>
                )}

                <button
                  type="submit"
                  disabled={submitting}
                  className="w-full rounded-md bg-brand px-4 py-2.5 text-sm font-semibold text-white shadow-sm transition-colors hover:bg-brand-dark disabled:cursor-not-allowed disabled:opacity-60"
                >
                  {submitting ? "Signing in…" : "Sign in"}
                </button>

                <button
                  type="button"
                  onClick={() => switchMode("forgot")}
                  className="block w-full text-center text-xs text-slate-500 hover:text-slate-700"
                >
                  Forgot password?
                </button>
              </form>
            </>
          ) : (
            <>
              <h2 className="mb-1 text-xl font-semibold text-slate-900">
                Reset your password
              </h2>
              <p className="mb-6 text-sm text-slate-500">
                Enter your email and we&apos;ll send you a reset link.
              </p>

              <form onSubmit={handleForgotPassword} className="space-y-4">
                <div>
                  <label
                    htmlFor="reset-email"
                    className="block text-xs font-medium text-slate-700"
                  >
                    Email
                  </label>
                  <input
                    id="reset-email"
                    type="email"
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    required
                    autoComplete="email"
                    className="mt-1 block w-full rounded-md border border-slate-300 px-3 py-2 text-sm shadow-sm focus:border-brand focus:outline-none focus:ring-1 focus:ring-brand"
                  />
                </div>

                {error && (
                  <p className="rounded-md bg-red-50 px-3 py-2 text-xs text-red-700">
                    {error}
                  </p>
                )}

                {notice && (
                  <p className="rounded-md bg-emerald-50 px-3 py-2 text-xs text-emerald-700">
                    {notice}
                  </p>
                )}

                <button
                  type="submit"
                  disabled={submitting}
                  className="w-full rounded-md bg-brand px-4 py-2.5 text-sm font-semibold text-white shadow-sm transition-colors hover:bg-brand-dark disabled:cursor-not-allowed disabled:opacity-60"
                >
                  {submitting ? "Sending…" : "Send reset link"}
                </button>

                <button
                  type="button"
                  onClick={() => switchMode("signin")}
                  className="block w-full text-center text-xs text-slate-500 hover:text-slate-700"
                >
                  Back to sign in
                </button>
              </form>
            </>
          )}
        </div>

        <p className="mt-6 text-center text-xs text-slate-500">
          By signing in, you agree to the Avansa terms of service.
        </p>
      </div>
    </div>
  );
}
