import { redirect } from "next/navigation";
import { revalidatePath } from "next/cache";

import { PageHeader } from "@/components/ui/page-header";
import { serverApi } from "@/lib/server-api";

import { CreateBusinessForm } from "./create-business-form";
import { InviteOwnerForm, type InviteResult } from "./invite-owner-form";
import { ReleasePhoneButton, type ReleasePhoneResult } from "./release-phone-button";

/** The business's AI phone line (E.164), or null when it has none. Only a
 *  line with a Vapi id is real — a display-only value is a stale placeholder. */
function aiLine(b: { settings_json: Record<string, unknown> }): string | null {
  const number = b.settings_json?.vapi_phone_number;
  const vapiId = b.settings_json?.vapi_phone_number_id;
  return typeof number === "string" && vapiId ? number : null;
}

/**
 * Admin console: list every business in the system, create new ones,
 * invite the initial owner for each, and release a business's AI phone line.
 * Routes are gated by the backend's
 * ``require_platform_admin`` guard; this page also redirects non-admins
 * to /overview so the URL isn't an obvious target.
 */
export default async function AdminPage() {
  const sapi = await serverApi();

  let me: Awaited<ReturnType<typeof sapi.getMe>> | null = null;
  try {
    me = await sapi.getMe();
  } catch {
    redirect("/login");
  }
  if (!me?.platform_admin) {
    redirect("/overview");
  }

  let businesses: Awaited<ReturnType<typeof sapi.listAdminBusinesses>> = [];
  let live = true;
  try {
    businesses = await sapi.listAdminBusinesses();
  } catch {
    live = false;
  }

  async function createBusiness(formData: FormData) {
    "use server";
    const name = String(formData.get("name") ?? "").trim();
    const vertical = String(formData.get("vertical") ?? "").trim();
    const timezone = String(formData.get("timezone") ?? "America/Los_Angeles");
    const business_phone = String(formData.get("business_phone") ?? "").trim() || null;
    const plan = String(formData.get("plan") ?? "pilot");
    if (!name || !vertical) return;

    const sapi2 = await serverApi();
    await sapi2.createAdminBusiness({
      name,
      vertical,
      timezone,
      business_phone,
      plan,
    });
    revalidatePath("/admin");
  }

  async function inviteOwner(formData: FormData): Promise<InviteResult> {
    "use server";
    const business_id = String(formData.get("business_id") ?? "");
    const email = String(formData.get("email") ?? "").trim();
    if (!business_id || !email) {
      return { ok: false, error: "Enter an email address first." };
    }
    try {
      const sapi2 = await serverApi();
      const res = await sapi2.inviteAdminOwner(business_id, email);
      revalidatePath("/admin");
      return {
        ok: true,
        email,
        viaStub: res.via_stub,
        alreadyMember: res.already_member,
        alreadyRegistered: res.already_registered,
        recoverySent: res.recovery_sent,
      };
    } catch (e) {
      return {
        ok: false,
        error: e instanceof Error ? e.message : "Couldn't send the invite.",
      };
    }
  }

  async function releasePhone(formData: FormData): Promise<ReleasePhoneResult> {
    "use server";
    const business_id = String(formData.get("business_id") ?? "");
    if (!business_id) {
      return { ok: false, error: "Missing business." };
    }
    try {
      const sapi2 = await serverApi();
      const res = await sapi2.releaseAdminBusinessPhone(business_id);
      revalidatePath("/admin");
      return { ok: true, releasedNumber: res.released_number };
    } catch (e) {
      return {
        ok: false,
        error: e instanceof Error ? e.message : "Couldn't release the number.",
      };
    }
  }

  return (
    <div className="space-y-8">
      <PageHeader
        title="Admin"
        description="Create tenants, invite their initial owner, and release AI phone lines. Platform-admin only."
      />

      {!live && (
        <p className="rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-800">
          Couldn&apos;t reach the backend. Showing an empty list.
        </p>
      )}

      <section className="rounded-lg border border-slate-200 bg-white p-6 shadow-sm">
        <h2 className="mb-4 text-lg font-semibold text-slate-900">
          Create a new business
        </h2>
        <CreateBusinessForm action={createBusiness} />
      </section>

      <section>
        <h2 className="mb-4 text-lg font-semibold text-slate-900">
          Businesses ({businesses.length})
        </h2>
        <div className="overflow-hidden rounded-lg border border-slate-200 bg-white shadow-sm">
          <table className="w-full text-sm">
            <thead className="bg-slate-50 text-left text-xs uppercase tracking-wide text-slate-500">
              <tr>
                <th className="px-4 py-2">Name</th>
                <th className="px-4 py-2">Vertical</th>
                <th className="px-4 py-2">Plan</th>
                <th className="px-4 py-2">Phone</th>
                <th className="px-4 py-2">AI line</th>
                <th className="px-4 py-2">Invite owner</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-200">
              {businesses.map((b) => {
                const line = aiLine(b);
                return (
                  <tr key={b.id}>
                    <td className="px-4 py-3 font-medium text-slate-900">{b.name}</td>
                    <td className="px-4 py-3 text-slate-700">{b.vertical}</td>
                    <td className="px-4 py-3 text-slate-700">{b.plan}</td>
                    <td className="px-4 py-3 text-slate-700">
                      {b.business_phone ?? <span className="text-slate-400">—</span>}
                    </td>
                    <td className="px-4 py-3 text-slate-700">
                      {line ? (
                        <div className="space-y-1.5">
                          <span className="font-mono text-xs">{line}</span>
                          <ReleasePhoneButton
                            businessId={b.id}
                            phoneNumber={line}
                            action={releasePhone}
                          />
                        </div>
                      ) : (
                        <span className="text-slate-400">—</span>
                      )}
                    </td>
                    <td className="px-4 py-3">
                      <InviteOwnerForm businessId={b.id} action={inviteOwner} />
                    </td>
                  </tr>
                );
              })}
              {businesses.length === 0 && (
                <tr>
                  <td colSpan={6} className="px-4 py-6 text-center text-slate-500">
                    No businesses yet — create one above.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
