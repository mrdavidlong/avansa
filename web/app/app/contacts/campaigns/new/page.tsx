import Link from "next/link";
import { PageHeader } from "@/components/ui/page-header";
import { requireAuth } from "@/lib/require-auth";
import { ComposeCampaign } from "./compose-campaign";

export default function NewCampaignPage() {
  requireAuth();
  return (
    <div>
      <div className="mb-3 text-sm">
        <Link href="/contacts/campaigns" className="text-slate-500 underline underline-offset-2">
          ← Email campaigns
        </Link>
      </div>
      <PageHeader
        title="New email campaign"
        description="Pick who gets it, write it (or let the AI draft it), and send. It goes out between 9am and 8pm your time."
      />
      <ComposeCampaign />
    </div>
  );
}
