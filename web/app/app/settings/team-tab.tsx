"use client";

import { useEffect, useState } from "react";
import { Trash2 } from "lucide-react";
import { api } from "@/lib/api";

type TeamUser = Awaited<ReturnType<typeof api.listTeamUsers>>[number];

export function TeamTab() {
  const [users, setUsers] = useState<TeamUser[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [inviteEmail, setInviteEmail] = useState("");
  const [inviteRole, setInviteRole] = useState<"owner" | "staff">("staff");
  const [inviting, setInviting] = useState(false);
  const [inviteResult, setInviteResult] = useState<string | null>(null);
  const [me, setMe] = useState<{ id: string; role: string } | null>(null);

  async function refresh() {
    setError(null);
    try {
      const [u, meRes] = await Promise.all([api.listTeamUsers(), api.getMe()]);
      setUsers(u);
      setMe({ id: meRes.id, role: meRes.role });
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to load team");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    refresh();
  }, []);

  async function handleInvite(e: React.FormEvent) {
    e.preventDefault();
    if (!inviteEmail.trim()) return;
    setInviting(true);
    setInviteResult(null);
    try {
      const r = await api.inviteTeamUser(inviteEmail.trim(), inviteRole);
      let message: string;
      if (r.already_member) {
        message = `${r.user.email} is already on this team — no new invite sent.`;
      } else if (r.already_registered) {
        message = r.recovery_sent
          ? `${r.user.email} already has an Avansa account — re-added, and a password-reset link was emailed so they can set a new password and sign in.`
          : `${r.user.email} already has an Avansa account — re-added. They sign in with their existing password (or use “Forgot password?”).`;
      } else if (r.via_stub) {
        message = `Invite stubbed (no Supabase configured). Invite link: ${r.invite_url ?? "—"}`;
      } else {
        message = `Invite sent to ${r.user.email}.`;
      }
      setInviteResult(message);
      setInviteEmail("");
      await refresh();
    } catch (err) {
      setInviteResult(
        err instanceof Error ? `Error: ${err.message}` : "Invite failed",
      );
    } finally {
      setInviting(false);
    }
  }

  async function handleRemove(userId: string) {
    if (!confirm("Remove this user from the business?")) return;
    try {
      await api.removeTeamUser(userId);
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to remove user");
    }
  }

  if (loading) return <p className="text-sm text-slate-500">Loading team…</p>;

  const isOwner = me?.role === "owner";

  return (
    <div className="space-y-6">
      {error && (
        <p className="rounded-md bg-red-50 px-3 py-2 text-sm text-red-700">
          {error}
        </p>
      )}

      <section>
        <h3 className="mb-3 text-sm font-semibold text-slate-900">
          Team members ({users.length})
        </h3>
        <div className="overflow-hidden rounded-md border border-slate-200 bg-white">
          <table className="w-full text-sm">
            <thead className="bg-slate-50 text-left text-xs uppercase tracking-wide text-slate-500">
              <tr>
                <th className="px-4 py-2">Email</th>
                <th className="px-4 py-2">Role</th>
                <th className="px-4 py-2 text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-200">
              {users.map((u) => (
                <tr key={u.id}>
                  <td className="px-4 py-3 font-medium text-slate-900">
                    {u.email}
                  </td>
                  <td className="px-4 py-3 text-slate-700">{u.role}</td>
                  <td className="px-4 py-3 text-right">
                    {isOwner && u.id !== me?.id ? (
                      <button
                        type="button"
                        onClick={() => handleRemove(u.id)}
                        className="inline-flex items-center gap-1 rounded-md border border-slate-300 px-2 py-1 text-xs text-slate-700 hover:bg-slate-50"
                      >
                        <Trash2 className="h-3 w-3" /> Remove
                      </button>
                    ) : (
                      <span className="text-xs text-slate-400">—</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      {isOwner && (
        <section className="rounded-md border border-slate-200 bg-white p-4">
          <h3 className="mb-3 text-sm font-semibold text-slate-900">
            Invite a team member
          </h3>
          <form
            onSubmit={handleInvite}
            className="flex flex-wrap items-end gap-3"
          >
            <label className="text-xs font-medium text-slate-700">
              Email
              <input
                type="email"
                value={inviteEmail}
                onChange={(e) => setInviteEmail(e.target.value)}
                required
                className="mt-1 block w-64 rounded-md border border-slate-300 px-3 py-2 text-sm shadow-sm focus:border-brand focus:outline-none focus:ring-1 focus:ring-brand"
              />
            </label>
            <label className="text-xs font-medium text-slate-700">
              Role
              <select
                value={inviteRole}
                onChange={(e) => setInviteRole(e.target.value as "owner" | "staff")}
                className="mt-1 block w-32 rounded-md border border-slate-300 bg-white px-3 py-2 text-sm shadow-sm focus:border-brand focus:outline-none focus:ring-1 focus:ring-brand"
              >
                <option value="staff">staff</option>
                <option value="owner">owner</option>
              </select>
            </label>
            <button
              type="submit"
              disabled={inviting}
              className="rounded-md bg-brand px-4 py-2 text-sm font-semibold text-white shadow-sm hover:bg-brand-dark disabled:opacity-60"
            >
              {inviting ? "Inviting…" : "Send invite"}
            </button>
          </form>
          {inviteResult && (
            <p className="mt-3 text-xs text-slate-600">{inviteResult}</p>
          )}
          <p className="mt-3 text-xs text-slate-400">
            Invitees receive a magic-link email from Supabase. They set their
            own password on first sign-in.
          </p>
        </section>
      )}
    </div>
  );
}
