import { redirectIfAuthed } from "@/lib/require-auth";
import LoginForm from "./login-form";

/**
 * Login page — Server Component wrapper.
 *
 * Bounces already-authenticated users to /overview so the back button after
 * sign-in doesn't drop them back on the login screen. The form itself lives
 * in login-form.tsx as a Client Component (it needs useState for the form
 * inputs and supabaseBrowser() for the sign-in call).
 */
export default function LoginPage() {
  redirectIfAuthed();
  return <LoginForm />;
}
