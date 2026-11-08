/**
 * "Bare" routes render their own full-screen chrome and must NOT be wrapped in
 * the dashboard shell (sidebar + padded main). Single source of truth so the
 * sidebar and the main shell can't drift out of sync.
 *
 * - `/widget` — embeddable chat widget (no app chrome).
 * - `/login` — sign-in screen.
 * - `/auth`  — invite / password-reset landing (e.g. /auth/set-password). These
 *   run before the user has a valid dashboard session, so showing the sidebar
 *   would leak whatever admin/other session is still open in this browser.
 * - `/c/`   — escalation claim page, opened from an alert text without a login.
 */
export function isBareRoute(pathname: string | null | undefined): boolean {
  if (!pathname) return false;
  return (
    pathname.startsWith("/widget") ||
    pathname.startsWith("/login") ||
    pathname.startsWith("/auth") ||
    pathname.startsWith("/c/")
  );
}
