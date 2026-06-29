import { cookies } from "next/headers";
import { makeApi } from "./api";
import {
  supabaseServerFromCookies,
  isSupabaseConfigured,
  ACTING_BUSINESS_COOKIE,
} from "./supabase";

/**
 * Returns an API client with the acting business injected from the
 * avansa_acting_biz cookie AND the Supabase session JWT injected as a
 * Bearer token. Call this from server components so the business switcher
 * is respected and the request is authenticated as the logged-in user.
 *
 * If Supabase isn't configured, the Authorization header is omitted and
 * the backend dev fallback handles the request.
 */
export async function serverApi() {
  const cookieStore = cookies();
  const headers: Record<string, string> = {};

  const actingBiz = cookieStore.get(ACTING_BUSINESS_COOKIE)?.value;
  if (actingBiz) {
    headers["X-Avansa-Acting-Business-Id"] = actingBiz;
  }

  if (isSupabaseConfigured()) {
    const supabase = supabaseServerFromCookies(cookieStore);
    const {
      data: { session },
    } = await supabase.auth.getSession();
    if (session?.access_token) {
      headers["Authorization"] = `Bearer ${session.access_token}`;
    }
  }

  return makeApi(headers);
}
