import { PageHeader } from "@/components/ui/page-header";
import { api } from "@/lib/api";
import { SettingsTabs } from "./settings-tabs";

async function loadSettings() {
  try {
    const [business, services, providers] = await Promise.all([
      api.getBusiness(),
      api.listServices(),
      api.listProviders(),
    ]);
    return { business, services, providers, live: true };
  } catch {
    return { business: null, services: [], providers: [], live: false };
  }
}

export default async function SettingsPage() {
  const { business, services, providers, live } = await loadSettings();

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
      <SettingsTabs
        initialBusiness={business}
        initialServices={services}
        initialProviders={providers}
        live={live}
      />
    </div>
  );
}
