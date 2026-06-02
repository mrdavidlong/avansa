import { NextResponse, type NextRequest } from "next/server";

/**
 * Route guard: redirects unauthenticated requests for protected pages to
 * /login, and bounces authenticated users away from /login.
 *
 * Important: we intentionally do NOT import @supabase/ssr here. Middleware
 * runs in the Edge runtime in production (V8 isolates, no Node globals like
 * __dirname/__filename), and @supabase/ssr's transitive deps reference those
 * Node-only globals — causing a `ReferenceError: __dirname is not defined`
 * crash on every request. (Local dev works because the dev server runs
 * middleware in Node.)
 *
 * Pattern (per Supabase's official Next.js 14 guidance): middleware does a
 * lightweight cookie-presence check for UX redirects only. The real JWT
 * validation happens in server components via lib/server-api.ts, which
 * calls supabaseServerFromCookies() with a full cookie-aware client. So
 * forging a presence cookie doesn't get past the data layer — it just
 * gets past the redirect, after which API calls reject as unauthenticated.
 *
 * Supabase auth cookies follow the pattern `sb-<project-ref>-auth-token`.
 * Checking for any cookie matching `sb-*-auth-token` is reliable across
 * project-ref changes and avoids hard-coding the ref into the bundle.
 */
export async function middleware(req: NextRequest) {
  const path = req.nextUrl.pathname;
  const isLogin = path === "/login" || path.startsWith("/login/");

  const hasSessionCookie = req.cookies
    .getAll()
    .some((c) => c.name.startsWith("sb-") && c.name.endsWith("-auth-token"));

  if (!hasSessionCookie && !isLogin) {
    const url = req.nextUrl.clone();
    url.pathname = "/login";
    return NextResponse.redirect(url);
  }

  if (hasSessionCookie && isLogin) {
    const url = req.nextUrl.clone();
    url.pathname = "/overview";
    return NextResponse.redirect(url);
  }

  return NextResponse.next();
}

export const config = {
  // Run on all paths EXCEPT static assets, API routes, public widget, and Next
  // internals. The /widget route is intentionally public because it's embedded
  // on customer sites.
  matcher: [
    "/((?!_next/static|_next/image|favicon.ico|avansa-icon.svg|widget|api).*)",
  ],
};
