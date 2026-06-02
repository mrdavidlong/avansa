import { Suspense } from "react";
import { PageHeader } from "@/components/ui/page-header";
import { type Agent } from "@/lib/api";
import { serverApi } from "@/lib/server-api";
import { SettingsTabs } from "./settings-tabs";
import { requireAuth } from "@/lib/require-auth";

async function loadSettings() {
  try {
    const sapi = await serverApi();
    const [business, services, providers, agents] = await Promise.all([
      sapi.getBusiness(),
      sapi.listServices(),
      sapi.listProviders(),
      sapi.listAgents(),
    ]);
    const concierge: Agent | null = agents.find((a) => a.type === "concierge") ?? null;
    return { business, services, providers, concierge, live: true };
  } catch {
    return { business: null, services: [], providers: [], concierge: null, live: false };
  }
}

export default async function SettingsPage() {
  requireAuth();
  const { business, services, providers, concierge, live } = await loadSettings();

  return (
    <div>
      <PageHeader
        title="Settings"
        description="Configure your AI receptionist — services, pricing, and availability."
      />
      {!live && (
        <div className="mb-4 rounded-md border border-amber-200 bg-amber-50 px-4 py-2 text-xs text-amber-700">
          Could not reach API — start the backend to enable editing.
        </div>
      )}
      <Suspense>
        <SettingsTabs
          initialBusiness={business}
          initialServices={services}
          initialProviders={providers}
          initialAgent={concierge}
          live={live}
        />
      </Suspense>
    </div>
  );
}
