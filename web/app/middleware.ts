import { NextResponse, type NextRequest } from "next/server";
import { createServerClient, type CookieOptions } from "@supabase/ssr";

/**
 * Route guard: redirects unauthenticated requests for protected pages to
 * /login, and bounces authenticated users away from /login.
 *
 * If Supabase env vars aren't set (local dev before David hooks up Supabase),
 * the middleware passes through — the backend dev-mode fallback in
 * api/app/core/auth.py keeps the dashboard usable.
 */
export async function middleware(req: NextRequest) {
  const SUPABASE_URL = process.env.NEXT_PUBLIC_SUPABASE_URL;
  const SUPABASE_ANON_KEY = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY;

  // No Supabase configured → pass through (local dev escape hatch).
  if (!SUPABASE_URL || !SUPABASE_ANON_KEY) {
    return NextResponse.next();
  }

  const res = NextResponse.next();

  const supabase = createServerClient(SUPABASE_URL, SUPABASE_ANON_KEY, {
    cookies: {
      get(name: string) {
        return req.cookies.get(name)?.value;
      },
      set(name: string, value: string, options: CookieOptions) {
        res.cookies.set({ name, value, ...options });
      },
      remove(name: string, options: CookieOptions) {
        res.cookies.set({ name, value: "", ...options, maxAge: 0 });
      },
    },
  });

  const {
    data: { user },
  } = await supabase.auth.getUser();

  const path = req.nextUrl.pathname;
  const isLogin = path === "/login" || path.startsWith("/login/");

  if (!user && !isLogin) {
    const url = req.nextUrl.clone();
    url.pathname = "/login";
    return NextResponse.redirect(url);
  }

  if (user && isLogin) {
    const url = req.nextUrl.clone();
    url.pathname = "/overview";
    return NextResponse.redirect(url);
  }

  return res;
}

export const config = {
  // Run on all paths EXCEPT static assets, API routes, public widget, and Next
  // internals. The /widget route is intentionally public because it's embedded
  // on customer sites.
  matcher: [
    "/((?!_next/static|_next/image|favicon.ico|avansa-icon.svg|widget|api).*)",
  ],
};
